"""
全球舆情新闻看板 - 轻量 HTTP 服务（工作台内建版，2026-09-02 迁入，原 personal/news 零改动复制）
- 静态文件服务（index.html）
- /api/news        代理到 GDELT（无限制）
- /api/gnews       代理到 GNews API（日限100次，追踪配额）
- /api/thenewsapi  代理到 TheNewsAPI（日限100次，追踪配额）
- /api/quota       查看 API 配额使用情况

用法：
  python server.py   （由工作台按 app/apps.json 拉起）
  # 然后打开 http://localhost:58007
"""
import http.server
import urllib.request
import urllib.parse
import json
import os
import datetime
import logging
import ssl

PORT = int(os.environ.get('PORT', '58007'))
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QUOTA_FILE = os.path.join(BASE_DIR, 'quota.json')

GNEWS_API_KEY = '865e40770f1d6ca2c0d3240eb8defe8a'
THENEWSAPI_TOKEN = 'luruYGyqtUDQJ1bFBnixurReoAPTsdB3EWKRKLMv'
DAILY_LIMIT = 100

GDELT_URL = (
    'https://api.gdeltproject.org/api/v2/doc/doc'
    '?query=world+news&mode=artlist&maxrecords=50'
    '&format=json&timespan=24h&sort=DateDesc'
)
GNEWS_URL = (
    'https://gnews.io/api/v4/top-headlines'
    f'?token={GNEWS_API_KEY}&lang=en&max=10'
)
THENEWSAPI_URL = (
    'https://api.thenewsapi.com/v1/news/top'
    f'?api_token={THENEWSAPI_TOKEN}&locale=us&limit=3'
)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

# SSL context - disable cert verification for dev environment (Python 3.6.5 CA issues)
_SSL_CTX = ssl._create_unverified_context()


def _urlopen(url, timeout=10):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'application/json',
    })
    return urllib.request.urlopen(req, timeout=timeout, context=_SSL_CTX)


# ─── 配额管理 ──────────────────────────────────────────────────────────────

def load_quota():
    if os.path.exists(QUOTA_FILE):
        try:
            with open(QUOTA_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_quota(quota):
    try:
        with open(QUOTA_FILE, 'w') as f:
            json.dump(quota, f, indent=2)
    except Exception as e:
        logger.error('配额文件写入失败: %s', e)


def increment_usage(api_name):
    """增加 API 使用次数，返回 (used, remaining, over_limit)"""
    quota = load_quota()
    today = datetime.date.today().isoformat()
    api_data = quota.get(api_name, {'date': today, 'used': 0})
    if api_data.get('date') != today:
        api_data = {'date': today, 'used': 0}
    api_data['used'] += 1
    quota[api_name] = api_data
    save_quota(quota)
    used = api_data['used']
    remaining = max(0, DAILY_LIMIT - used)
    over_limit = used > DAILY_LIMIT
    logger.info('[%s] 今日已用: %d/%d，剩余免费次数: %d', api_name, used, DAILY_LIMIT, remaining)
    return used, remaining, over_limit


def get_quota_status():
    quota = load_quota()
    today = datetime.date.today().isoformat()
    result = {}
    for api_name in ['gnews', 'thenewsapi']:
        api_data = quota.get(api_name, {'date': today, 'used': 0})
        if api_data.get('date') != today:
            api_data = {'date': today, 'used': 0}
        used = api_data['used']
        result[api_name] = {
            'used': used,
            'limit': DAILY_LIMIT,
            'remaining': max(0, DAILY_LIMIT - used),
            'date': today,
        }
    result['gdelt'] = {
        'used': None,
        'limit': None,
        'remaining': None,
        'note': '免费无限制',
    }
    return result


# ─── HTTP 处理器 ───────────────────────────────────────────────────────────

class Handler(http.server.BaseHTTPRequestHandler):

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        if path == '/api/news':
            self._proxy_gdelt()
        elif path == '/api/gnews':
            self._proxy_gnews()
        elif path == '/api/thenewsapi':
            self._proxy_thenewsapi()
        elif path == '/api/quota':
            self._get_quota()
        elif path in ('/', '/index.html', ''):
            self._serve_file('index.html', 'text/html; charset=utf-8')
        else:
            self.send_response(404)
            self.end_headers()

    def _json_response(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def _proxy_gdelt(self):
        try:
            req = _urlopen(GDELT_URL)
            body = req.read()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            logger.error('[gdelt] 请求失败: %s', e)
            self._json_response({'error': str(e)}, 502)

    def _proxy_gnews(self):
        used, remaining, over_limit = increment_usage('gnews')
        if over_limit:
            logger.warning('[gnews] 已超出日限额 %d，拒绝请求', DAILY_LIMIT)
            self._json_response({'error': 'quota_exceeded', 'remaining': 0}, 429)
            return
        try:
            req = _urlopen(GNEWS_URL)
            body = req.read()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('X-Quota-Remaining', str(remaining))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            logger.error('[gnews] 请求失败: %s', e)
            self._json_response({'error': str(e)}, 502)

    def _proxy_thenewsapi(self):
        used, remaining, over_limit = increment_usage('thenewsapi')
        if over_limit:
            logger.warning('[thenewsapi] 已超出日限额 %d，拒绝请求', DAILY_LIMIT)
            self._json_response({'error': 'quota_exceeded', 'remaining': 0}, 429)
            return
        try:
            req = _urlopen(THENEWSAPI_URL)
            body = req.read()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('X-Quota-Remaining', str(remaining))
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            logger.error('[thenewsapi] 请求失败: %s', e)
            self._json_response({'error': str(e)}, 502)

    def _get_quota(self):
        self._json_response(get_quota_status())

    def _serve_file(self, filename, content_type):
        fpath = os.path.join(BASE_DIR, filename)
        try:
            with open(fpath, 'rb') as f:
                body = f.read()
            self.send_response(200)
            self.send_header('Content-Type', content_type)
            self.end_headers()
            self.wfile.write(body)
        except FileNotFoundError:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        """记录 HTTP 访问日志。

        参数:
            fmt: BaseHTTPRequestHandler 传入的日志格式字符串。
            *args: 用于格式化日志内容的参数。

        返回值:
            None。

        异常:
            本函数不主动抛出异常。
        """
        logger.info('[%s] %s', self.client_address[0], fmt % args)


if __name__ == '__main__':
    # 仅监听回环：工作台安全模型在 58990 一层做，子服务不对外暴露
    with http.server.HTTPServer(('127.0.0.1', PORT), Handler) as httpd:
        logger.info('Server started: http://localhost:%d', PORT)
        logger.info('Press Ctrl+C to stop')
        httpd.serve_forever()
