import http.server
import socketserver
import socket
import json
import os
import shutil
import urllib.parse
import re
import threading
import traceback
import sys
import time
import webview

try:
    import tkinter as tk
    from tkinter import filedialog
    TK_OK = True
except ImportError:
    TK_OK = False

PORT = 8000
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

dialog_lock = threading.Lock()

# ==================== STATE TRONG RAM ====================
shared_files = []
notes_list = []

# ==================== MULTIPART PARSER ====================
CHUNK_SIZE = 64 * 1024

def parse_multipart_stream(rfile, content_length, boundary):
    delim = b'--' + boundary
    buf = bytearray()
    remaining = content_length
    
    try:
        while remaining > 0:
            chunk = rfile.read(min(CHUNK_SIZE, remaining))
            if not chunk: break
            buf.extend(chunk)
            remaining -= len(chunk)
    except (ConnectionResetError, BrokenPipeError): return None

    if len(buf) < content_length: return None

    body = bytes(buf)
    parts = []
    segments = body.split(delim)
    
    for seg in segments:
        if not seg or seg.strip() in (b'', b'--'): continue
        if seg.startswith(b'\r\n'): seg = seg[2:]
        if seg.endswith(b'\r\n'): seg = seg[:-2]
        if b'\r\n\r\n' not in seg: continue

        header_blob, data = seg.split(b'\r\n\r\n', 1)
        headers = {}
        try:
            for line in header_blob.decode('utf-8', errors='replace').split('\r\n'):
                if ':' in line:
                    k, v = line.split(':', 1)
                    headers[k.strip().lower()] = v.strip()
        except Exception: continue

        cd = headers.get('content-disposition', '')
        m_name = re.search(r'name="([^"]*)"', cd)
        m_file = re.search(r'filename="([^"]*)"', cd)
        field_name = m_name.group(1) if m_name else None
        filename = m_file.group(1) if m_file else None

        if filename:
            safe = os.path.basename(filename).replace('\x00', '').strip() or 'unnamed'
            parts.append({'name': field_name, 'filename': safe, 'data': data})
        else:
            parts.append({'name': field_name, 'filename': None, 'data': data})
    return parts


# ==================== FILE PICKER ====================
def open_file_dialog():
    if not TK_OK: return None
    result = {'paths': []}
    def _run():
        with dialog_lock:
            root = tk.Tk()
            root.withdraw()
            root.attributes('-topmost', True)
            try:
                paths = filedialog.askopenfilenames(title='Chọn file để share', parent=root)
                result['paths'] = list(paths)
            finally:
                root.destroy()
    t = threading.Thread(target=_run)
    t.start()
    t.join()
    return result['paths']


# ==================== HANDLER ====================
class Handler(http.server.SimpleHTTPRequestHandler):
    timeout = 300

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE_DIR, **kwargs)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        
        if path == '/api/my-ip': return self._json({'ip': self._get_local_ip()})
        if path == '/api/is-local': return self._json({'is_local': self._is_local_client()})
        if path == '/api/files': return self._json({'files': self._files_with_urls()})
        if path == '/api/text': return self._json(notes_list)
        
        if path.startswith('/download/'):
            parts = path[len('/download/'):].split('/')
            idx_str = parts[0]
            return self._download(idx_str)
            
        if path == '/download-apk':
            self.send_response(302)
            self.send_header('Location', 'https://github.com/Automatic-Anywhere/share-file-local-apk/releases/latest/download/app-debug.apk')
            self.end_headers()
            return

        return super().do_GET()

    def do_POST(self):
        try:
            path = urllib.parse.urlparse(self.path).path
            if path == '/api/pick-files':
                if not self._is_local_client(): return self._json({'ok': False}, status=403)
                return self._pick_files()
            if path == '/api/upload': return self._upload_from_client()
            if path == '/api/remove-file': return self._remove_file()
            if path == '/api/text/save':
                length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(length)
                new_notes = json.loads(body.decode('utf-8'))
                if isinstance(new_notes, list):
                    global notes_list
                    notes_list = new_notes
                return self._json({'ok': True})
            
            if path == '/api/save-to-pc':
                length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(length)
                try:
                    data = json.loads(body.decode('utf-8'))
                    idx = int(data.get('idx', -1))
                    
                    if 0 <= idx < len(shared_files):
                        f = shared_files[idx]
                        download_dir = os.path.join(os.path.expanduser('~'), 'Downloads')
                        os.makedirs(download_dir, exist_ok=True)
                        save_path = os.path.join(download_dir, f['name'])
                        
                        base, ext = os.path.splitext(save_path)
                        counter = 1
                        while os.path.exists(save_path):
                            save_path = f"{base} ({counter}){ext}"
                            counter += 1
                            
                        with open(save_path, 'wb') as out:
                            out.write(f['data'])
                        return self._json({'ok': True, 'path': save_path})
                    return self._json({'ok': False, 'error': 'File not found'})
                except Exception as e:
                    return self._json({'ok': False, 'error': str(e)})
            
            self.send_error(404)
        except Exception as e:
            print('[ERROR]', e, file=sys.stderr)
            traceback.print_exc()
            try: self._json({'ok': False, 'error': str(e)}, status=500)
            except Exception: pass

    # ================== XỬ LÝ FILE ==================
    def _pick_files(self):
        if not TK_OK: return self._json({'ok': False, 'error': 'Thiếu tkinter'})
        paths = open_file_dialog()
        if not paths: return self._json({'ok': True, 'added': 0})
        
        added = 0
        for p in paths:
            if not os.path.isfile(p): continue
            with open(p, 'rb') as f:
                data = f.read()
            shared_files.append({
                'name': os.path.basename(p),
                'size': len(data),
                'data': data,
                'origin': 'local'
            })
            added += 1
        return self._json({'ok': True, 'added': added})

    def _upload_from_client(self):
        ctype = self.headers.get('Content-Type', '')
        if 'multipart/form-data' not in ctype: return self._json({'ok': False}, status=400)
        m = re.search(r'boundary=([^;]+)', ctype)
        boundary = m.group(1).strip().strip('"').encode('utf-8')
        length = int(self.headers.get('Content-Length', 0))
        
        parts = parse_multipart_stream(self.rfile, length, boundary)
        
        if parts is None:
            return self._json({'ok': False, 'error': 'Upload cancelled'}, status=400)
        
        saved = []
        for p in parts:
            if p.get('filename') and p.get('data'):
                shared_files.append({
                    'name': p['filename'],
                    'size': len(p['data']),
                    'data': p['data'],
                    'origin': 'remote'
                })
                saved.append({'name': p['filename'], 'size': len(p['data'])})
        return self._json({'ok': True, 'saved': saved})

    def _remove_file(self):
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length)
        try:
            target_name = json.loads(body.decode('utf-8')).get('name', '')
        except Exception: return self._json({'ok': False}, status=400)
        
        global shared_files
        new_list = [f for f in shared_files if f['name'] != target_name]
        removed = len(new_list) < len(shared_files)
        shared_files = new_list
        return self._json({'ok': removed})

    def _files_with_urls(self):
        out = []
        for idx, f in enumerate(shared_files):
            out.append({
                'idx': idx, 
                'name': f['name'],
                'size': f['size'], 
                'url': f'/download/{idx}/{urllib.parse.quote(f["name"])}',
                'origin': f.get('origin', 'local')
            })
        return out

    def _download(self, idx_str):
        try: idx = int(idx_str)
        except ValueError: return self.send_error(400)
        
        if idx < 0 or idx >= len(shared_files): return self.send_error(404)
        f = shared_files[idx]
        
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Disposition', f"attachment; filename*=UTF-8''{urllib.parse.quote(f['name'])}")
        self.send_header('Content-Length', str(f['size']))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        
        # Chia nhỏ dữ liệu để gửi đi, tránh treo RAM
        chunk_size = 64 * 1024
        data = f['data']
        for i in range(0, len(data), chunk_size):
            self.wfile.write(data[i:i+chunk_size])

    # ================== HELPERS ==================
    def _is_local_client(self):
        client_ip = self.client_address[0]
        return client_ip in ('127.0.0.1', '::1', 'localhost') or client_ip == self._get_local_ip()

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        try:
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError): pass

    @staticmethod
    def _get_local_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('8.8.8.8', 80))
            return s.getsockname()[0]
        except Exception: return '127.0.0.1'
        finally: s.close()

    def log_message(self, fmt, *args):
        if args and str(args[1]) not in ('200', '304'): super().log_message(fmt, *args)


class ThreadingTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


def start_server():
    server = ThreadingTCPServer(('0.0.0.0', PORT), Handler)
    server.serve_forever()

if __name__ == '__main__':
    server_thread = threading.Thread(target=start_server, daemon=True)
    server_thread.start()
    time.sleep(1)

    print("Đang mở giao diện App...")
    window = webview.create_window(
        title='File Share App (Máy tính)', 
        url=f'http://localhost:{PORT}', 
        width=900, 
        height=800,
        resizable=True
    )
    webview.start()
    sys.exit(0)