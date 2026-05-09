import io
import json
import os
import time
import threading
import zipfile
from flask import Flask, jsonify, render_template, request

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 500 * 1024 * 1024  # 500 MB


def _extract_messages(mapping, current_node):
    """Walk ChatGPT's message tree from current_node to root, return ordered messages."""
    if not mapping or not current_node:
        return []
    messages = []
    node_id = current_node
    visited = set()
    while node_id and node_id not in visited:
        visited.add(node_id)
        node = mapping.get(node_id, {})
        msg = node.get('message')
        if msg:
            role = (msg.get('author') or {}).get('role', '')
            content = msg.get('content') or {}
            text = ''
            ctype = content.get('content_type', '')
            if ctype == 'text':
                text = '\n'.join(str(p) for p in content.get('parts', []) if p)
            elif ctype == 'multimodal_text':
                text = '\n'.join(str(p) for p in content.get('parts', []) if isinstance(p, str) and p)
            if text.strip() and role in ('user', 'assistant'):
                messages.append({
                    'role': role,
                    'content': text.strip(),
                    'create_time': msg.get('create_time'),
                })
        node_id = node.get('parent')
    messages.reverse()
    return messages


def _parse_chatgpt_zip(zip_bytes):
    result = {'user': None, 'conversations': [], 'memories': [], 'files': []}
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        result['files'] = zf.namelist()

        if 'user.json' in result['files']:
            with zf.open('user.json') as f:
                result['user'] = json.load(f)

        for mem_file in ('memory.json', 'memories.json'):
            if mem_file in result['files']:
                with zf.open(mem_file) as f:
                    result['memories'] = json.load(f)
                break

        if 'conversations.json' in result['files']:
            with zf.open('conversations.json') as f:
                raw = json.load(f)
            convs = []
            for c in raw:
                msgs = _extract_messages(c.get('mapping', {}), c.get('current_node'))
                if msgs:  # skip empty conversations
                    convs.append({
                        'id': c.get('id', ''),
                        'title': c.get('title') or 'Untitled',
                        'create_time': c.get('create_time'),
                        'update_time': c.get('update_time'),
                        'messages': msgs,
                    })
            convs.sort(key=lambda x: x.get('create_time') or 0, reverse=True)
            result['conversations'] = convs

    return result


@app.route('/')
def home():
    return render_template('index.html')


@app.route('/api')
def api():
    return jsonify(message='Hello World from the API!')


@app.route('/api/parse-export', methods=['POST'])
def parse_export():
    if 'file' not in request.files:
        return jsonify({'error': 'No file provided'}), 400
    f = request.files['file']
    if not f.filename.lower().endswith('.zip'):
        return jsonify({'error': 'Please upload a .zip file exported from ChatGPT'}), 400
    try:
        data = _parse_chatgpt_zip(f.read())
        return jsonify(data)
    except zipfile.BadZipFile:
        return jsonify({'error': 'Invalid ZIP file — make sure you upload the ChatGPT export ZIP'}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/load')
def load():
    def burn():
        end = time.time() + 30
        while time.time() < end:
            x = 0
            for i in range(10**6):
                x += i ** 2

    num_threads = os.cpu_count() or 4
    threads = []
    for _ in range(num_threads):
        t = threading.Thread(target=burn)
        t.start()
        threads.append(t)
    for t in threads:
        t.join()

    return f'Heavy load generated on {num_threads} threads for 30s.'


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080)
