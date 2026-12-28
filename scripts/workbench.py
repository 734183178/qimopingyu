"""千问办公本地工作台。Python 3.9+ 标准库。

页面直接使用原版《期末评语工作台.html》，不改动其任何一行；
仅在提供页面时外挂 assets/bridge.js，使 AI 写入与老师手动操作双向同步。
"""
import argparse, json, os, re, secrets, sqlite3, subprocess, sys, time, webbrowser
from pathlib import Path
from http.server import BaseHTTPRequestHandler, HTTPServer
from http.client import HTTPConnection

ASSETS = Path(__file__).resolve().parents[1] / 'assets'
PAGE = ASSETS / '期末评语工作台.html'
BRIDGE = ASSETS / 'bridge.js'
ROOT = Path.home() / '.qwen-term-comments'
LIMIT = 8 * 1024 * 1024
KEY = 'shiguang-prototype-v1'
STAGES = ['幼儿园', '小学', '初中', '高中']
STYLES = ['温暖鼓励', '严谨客观', '诗意文采', '幽默风趣', '亲切自然', '成长对话', '目标引导', '真诚赞赏']
THEMES = 'green warm sea blossom moon bamboo daisy snow lantern plain'.split()
SETTINGS = {'stage', 'age', 'scene', 'defaultStyle', 'min', 'max', 'countMode'}
CONFIG = SETTINGS | {'title', 'teacher', 'theme'}
TEXT = dict(id=64, name=60, traits=300, grade=30, extra=2000, comment=2000)
EDITABLE = set(TEXT) | {'focus', 'grow', 'history', 'final', 'manual', '_aiComment'}
DEFAULT = dict(format=KEY, rev=0,
               settings=dict(stage='小学', age='', scene=0, defaultStyle='亲切自然',
                             min=80, max=100, countMode='all'),
               students=[], page=0, index=0, theme='warm', teacher='', title='',
               demo=False, pending='')

def require(ok, msg):
    if not ok:
        raise ValueError(msg)

def valid(obj):
    require(type(obj) is dict, '班级文件格式不正确')
    require(obj.get('format') == KEY, '班级备份格式不匹配')
    require(type(obj.get('rev')) is int and obj['rev'] >= 0, 'rev 应为整数')
    s = obj.get('settings')
    require(type(s) is dict and SETTINGS <= set(s), '设置字段不完整')
    require(s['stage'] in STAGES and s['defaultStyle'] in STYLES, '学段或风格无效')
    require(type(s['age']) is str and len(s['age']) <= 60 and type(s['countMode']) is str and len(s['countMode']) <= 60, '年龄或字数模式有误')
    require(type(s['scene']) is int and 0 <= s['scene'] <= 10, '场景无效')
    require(all(type(s[k]) is int and 80 <= s[k] <= 500 for k in ('min', 'max')) and s['min'] <= s['max'], '字数范围应在 80–500 之间')
    for k, n in [('title', 80), ('teacher', 22)]:
        require(type(obj.get(k)) is str and len(obj[k]) <= n, k + ' 格式不正确')
    require(obj.get('theme') in THEMES, '主题无效')
    require(obj.get('page') in (0, 1, 2), '页面无效')
    require(obj.get('demo') is False, '示例数据不能同步')
    rows = obj.get('students')
    require(type(rows) is list and len(rows) <= 500, '每班最多 500 人')
    require(type(obj.get('index')) is int and 0 <= obj['index'] < max(1, len(rows)), '索引无效')
    ids = set()
    for r in rows:
        require(type(r) is dict, '学生格式不正确')
        for k, n in TEXT.items():
            require(type(r.get(k)) is str and len(r[k]) <= n, k + ' 格式不正确')
        require(re.fullmatch('[A-Za-z0-9_-]+', r['id']) and r['id'] not in ids and r['name'].strip(), '姓名为空或学生编号重复')
        ids.add(r['id'])
        for k in ('focus', 'grow'):
            require(type(r.get(k)) is list and len(r[k]) <= 30 and all(type(x) is str and len(x) <= 60 for x in r[k]), k + ' 有误')
        h = r.get('history')
        require(type(h) is list and len(h) <= 8 and all(type(x) is dict and type(x.get('content')) is str and len(x['content']) <= 2000 for x in h), '历史记录有误')
        for k in ('final', 'manual'):
            require(type(r.get(k, False)) is bool, k + ' 应为布尔')
        require(not r.get('final') or r['comment'].strip(), '空稿不能定稿')
    require(len(dumps(obj).encode()) <= LIMIT, '班级文件超过 8 MB，请先备份并分班')
    return obj

def marks(obj):
    """老师页面回传时：本地生成或手改的评语自动加保护，AI 不得覆盖。"""
    for r in obj['students']:
        r.setdefault('manual', False)
        r.setdefault('final', False)
        ai = r.get('_aiComment')
        if isinstance(ai, str) and r['comment'] != ai:
            r['manual'] = True
    return obj

def dumps(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def read(db):
    return json.loads(db.execute('SELECT body FROM class WHERE id=1').fetchone()[0])

def write(db, obj):
    obj['rev'] += 1
    db.execute('UPDATE class SET body=? WHERE id=1', (dumps(valid(obj)),))
    return obj['rev']

def apply(db, patch):
    require(type(patch) is dict and set(patch) <= {'rev', 'settings', 'add', 'edit'}, '仅允许 rev、settings、add、edit')
    with db:
        db.execute('BEGIN IMMEDIATE')
        obj = read(db)
        require(patch.get('rev') == obj['rev'], '版本已变化，请重新 read 并保留老师的修改')
        config = patch.get('settings', {})
        require(type(config) is dict and set(config) <= CONFIG, '设置字段有误')
        for k, v in config.items():
            if k in SETTINGS:
                obj['settings'][k] = v
            else:
                obj[k] = v
        rows = obj['students']
        index = {r['id']: r for r in rows}
        edited = set()
        for a in patch.get('edit', []):
            require(type(a) is dict and set(a) <= EDITABLE and a.get('id') in index, '请按已有学生 id 修改')
            r = index[a['id']]
            require(r['id'] not in edited, '同一位学生出现两次')
            edited.add(r['id'])
            require(not r['final'] and not r.get('manual'), r['id'] + ' 已定稿或手改，请由老师在页面解除保护')
            if 'comment' in a and r['comment'] and a['comment'] != r['comment']:
                require(isinstance(a['comment'], str) and a['comment'].strip(), '不能清空已有评语')
                r['history'] = ([{'content': r['comment']}] + r['history'])[:8]
            r.update(a)
            if 'comment' in a:
                r['_aiComment'] = a['comment']
        for a in patch.get('add', []):
            if isinstance(a, str):
                a = {'name': a}
            require(type(a) is dict and set(a) <= EDITABLE - {'id', 'final', 'manual', 'history', '_aiComment'}, '新增只接受姓名、特点、观察和正文')
            r = dict(id='s_' + secrets.token_hex(6), name='', traits='', focus=[], grow=[],
                     grade='', extra='', comment='', history=[], final=False, manual=False)
            r.update(a)
            if r['comment']:
                r['_aiComment'] = r['comment']
            rows.append(r)
        rev = write(db, obj)
    return dict(rev=rev, total=len(rows), added=len(patch.get('add', [])), edited=len(edited),
                drafts=sum(bool(r['comment']) for r in rows),
                protected=sum(r['final'] or r.get('manual', False) for r in rows))

def page_html(data=None):
    """原版页面 + 外挂桥接；不改动磁盘上的原版 HTML。"""
    t = PAGE.read_text(encoding='utf-8')
    t = t.replace("default-src 'none'; img-src", "default-src 'none'; connect-src 'self'; img-src", 1)
    inject = ''
    if data is not None:
        inject += '<script>window.__QTC_BOOK__=' + dumps(data).replace('<', r'\u003c').replace('>', r'\u003e') + ';</script>\n'
    inject += '<script>\n' + BRIDGE.read_text(encoding='utf-8') + '\n</script>\n'
    return t.replace('</body>', inject + '</body>', 1).encode('utf-8')

class Local(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def reply(self, code, data, mime='application/json'):
        b = data if isinstance(data, bytes) else dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', mime + '; charset=utf-8')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        try:
            host = '127.0.0.1:' + str(self.server.server_port)
            if self.headers.get('Host') != host or self.headers.get('Origin', 'http://' + host) != 'http://' + host:
                return self.reply(403, {})
            if self.command == 'GET' and self.path == '/':
                return self.reply(200, page_html(), 'text/html')
            if not secrets.compare_digest(self.headers.get('X-Session', ''), self.server.key):
                return self.reply(403, {})
            if self.path == '/ping':
                return self.reply(200, {'ready': True})
            if self.path == '/stop' and self.command == 'POST':
                self.server.end = 0
                return self.reply(200, {'stopped': True})
            if self.path != '/state':
                return self.reply(404, {})
            self.server.end = time.monotonic() + 3600
            db = self.server.db
            if self.command == 'GET':
                return self.reply(200, read(db))
            size = int(self.headers.get('Content-Length', 0))
            require(0 < size <= LIMIT, '文件长度无效')
            obj = marks(valid(json.loads(self.rfile.read(size))))
            with db:
                db.execute('BEGIN IMMEDIATE')
                old = read(db)
                if old['rev'] != obj['rev']:
                    return self.reply(409, {'error': '有新修改'})
                rev = write(db, obj)
            self.reply(200, {'rev': rev})
        except (ValueError, TypeError, KeyError, sqlite3.Error) as exc:
            self.reply(400, {'error': str(exc)})
    do_POST = do_GET

def session(db, stop=False):
    stored = db.execute('SELECT port,token FROM session').fetchone()
    if stored:
        port, key = stored
        client = HTTPConnection('127.0.0.1', port, timeout=2)
        try:
            client.request('POST' if stop else 'GET', '/stop' if stop else '/ping', headers={'X-Session': key})
            if client.getresponse().status == 200:
                return 'http://127.0.0.1:%d/#%s' % (port, key)
        except (OSError, ValueError):
            pass
        finally:
            client.close()

def serve(db):
    with HTTPServer(('127.0.0.1', 0), Local) as server:
        server.timeout = 2
        server.key = secrets.token_urlsafe(32)
        server.db = db
        server.end = time.monotonic() + 3600
        with db:
            db.execute('DELETE FROM session')
            db.execute('INSERT INTO session VALUES(?,?)', (server.server_port, server.key))
        while time.monotonic() < server.end:
            server.handle_request()
        with db:
            db.execute('DELETE FROM session WHERE token=?', (server.key,))

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('command', choices=['open', 'start', 'read', 'apply', 'stop', 'serve', 'snapshot', 'list'])
    parser.add_argument('--book', default='main')
    parser.add_argument('--file', type=Path)
    a = parser.parse_args()
    if hasattr(os, 'umask'):
        os.umask(0o077)
    try:
        ROOT.mkdir(exist_ok=True, mode=0o700)
    except FileExistsError:
        if not ROOT.is_dir():
            raise
    require(re.fullmatch('[A-Za-z0-9_-]{1,40}', a.book), '班级代号限英文、数字、下划线和短横线')
    if a.command == 'list':
        print(dumps(sorted(p.stem for p in ROOT.glob('*.sqlite3'))))
        return
    db = sqlite3.connect(str(ROOT / (a.book + '.sqlite3')))
    with db:
        db.execute('CREATE TABLE IF NOT EXISTS class(id INTEGER PRIMARY KEY,body TEXT)')
        db.execute('CREATE TABLE IF NOT EXISTS session(port INTEGER,token TEXT)')
        db.execute('INSERT OR IGNORE INTO class VALUES(1,?)', (dumps(DEFAULT),))
    if a.command == 'serve':
        return serve(db)
    if a.command == 'read':
        data = read(db)
        for r in data['students']:
            r.pop('history', None)
            r.pop('_aiComment', None)
        print(dumps(data))
    elif a.command == 'apply':
        raw = a.file.read_bytes() if a.file else sys.stdin.buffer.read(LIMIT + 1)
        require(len(raw) <= LIMIT, '输入过大')
        print(dumps(apply(db, json.loads(raw.decode('utf-8-sig')))))
    elif a.command == 'snapshot':
        require(a.file and a.file.suffix.lower() == '.html', '指定新的 --file 文件名.html')
        with a.file.open('xb') as f:
            f.write(page_html(read(db)))
        print('独立副本已保存，修改不会自动回传')
    elif a.command == 'stop':
        print('已停止' if session(db, True) else '未运行')
    else:
        url = session(db)
        if not url:
            opts = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
            child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'serve', '--book', a.book],
                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **opts)
            for _ in range(80):
                time.sleep(.1)
                url = session(db)
                if url or child.poll() is not None:
                    break
        require(url, '本地服务未能启动，可用 snapshot 生成独立副本')
        if a.command == 'open' and webbrowser.open(url):
            print('已请求浏览器打开工作台')
        else:
            print(url)
    db.close()

if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, TypeError) as error:
        print('未完成', error)
        sys.exit(1)
