# -*- coding: utf-8 -*-
"""邮件源适配层：同一套接口，两个后端。

    source = build_source("gmail_api")   # 官方 API（主）
    source = build_source("imap")        # IMAP over SSL（备用/立即可用）
    mails  = source.fetch(since_days=90, keywords=[...], senders=[...])

统一返回的每封信：
    {"source_id","from_name","from_addr","subject","date","body","snippet","link"}

两条铁律：
  * **只读**：IMAP 走 EXAMINE + BODY.PEEK，绝不落 \\Seen 标记；Gmail API 本身不改读状态。
  * **不改邮箱状态**：不建标签、不移动邮件、不删邮件。

Gmail API 通道需要 OAuth 桌面客户端凭据（Google Cloud Console 建项目 → 启用 Gmail API
→ 建「桌面应用」客户端 → 下载 credentials.json 放到 data/wool/credentials.json），
首次授权后 token.json 落在 data/wool/。两个文件都不进版本库、不进导出。
"""
import base64
import datetime
import email
import email.header
import html as html_mod
import imaplib
import json
import os
import re

import accounts  # 同目录

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(BASE)), "data", "wool")
CREDENTIALS_JSON = os.path.join(DATA_DIR, "credentials.json")
TOKEN_JSON = os.path.join(DATA_DIR, "token.json")

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
ACCOUNT_NAME = "gmail"          # 账号库里的条目名

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.S | re.I)
_WS_RE = re.compile(r"[ \t\r\f\v]+")
_MULTINL_RE = re.compile(r"\n{3,}")


class MailSourceError(RuntimeError):
    """邮件源不可用或取信失败。"""


# ══════════════════════════════════════════════════════════════════════════════
# 公共工具
# ══════════════════════════════════════════════════════════════════════════════
def decode_header_value(raw):
    """解码 MIME 编码的邮件头（Subject 常见 base64 / quoted-printable）。"""
    if not raw:
        return ""
    try:
        parts = email.header.decode_header(raw)
        out = []
        for text, charset in parts:
            if isinstance(text, bytes):
                out.append(text.decode(charset or "utf-8", "replace"))
            else:
                out.append(text)
        return "".join(out).strip()
    except Exception:
        return str(raw)


def html_to_text(raw):
    """把 HTML 正文压成纯文本。够用即可，不追求排版还原。"""
    if not raw:
        return ""
    txt = _SCRIPT_RE.sub(" ", raw)
    txt = re.sub(r"<\s*br\s*/?\s*>", "\n", txt, flags=re.I)
    txt = re.sub(r"</\s*(p|div|tr|li|h[1-6])\s*>", "\n", txt, flags=re.I)
    txt = _TAG_RE.sub(" ", txt)
    txt = html_mod.unescape(txt)
    txt = _WS_RE.sub(" ", txt)
    txt = "\n".join(line.strip() for line in txt.splitlines())
    return _MULTINL_RE.sub("\n\n", txt).strip()


def _extract_body(msg):
    """从 email.message 里取正文文本，优先 text/plain。"""
    plain, rich = [], []
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            if part.get_filename():
                continue
            if ctype not in ("text/plain", "text/html"):
                continue
            try:
                payload = part.get_payload(decode=True)
            except Exception:
                continue
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, "replace")
            except (LookupError, UnicodeDecodeError):
                text = payload.decode("utf-8", "replace")
            (plain if ctype == "text/plain" else rich).append(text)
    else:
        try:
            payload = msg.get_payload(decode=True)
        except Exception:
            payload = None
        if isinstance(payload, bytes):
            charset = msg.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, "replace")
            except (LookupError, UnicodeDecodeError):
                text = payload.decode("utf-8", "replace")
            if msg.get_content_type() == "text/html":
                rich.append(text)
            else:
                plain.append(text)
    body = "\n".join(plain).strip()
    if not body:
        body = html_to_text("\n".join(rich))
    return body


def _addr_of(header_value):
    """从 '名字 <mail@x>' 里取出邮箱地址。"""
    m = re.search(r"<([^>]+)>", header_value or "")
    if m:
        return m.group(1).strip()
    m = re.search(r"[\w.+-]+@[\w.-]+\.[\w.-]+", header_value or "")
    return m.group(0) if m else ""


def _name_of(header_value):
    name = re.sub(r"<[^>]+>", "", header_value or "").strip()
    return name.strip('"').strip()


def _parse_internal_date(raw):
    """IMAP INTERNALDATE '12-Dec-2026 09:33:21 +0800' -> datetime"""
    try:
        return datetime.datetime.strptime(raw.strip().strip('"'), "%d-%b-%Y %H:%M:%S %z")
    except Exception:
        return None


def _filter_mails(mails, keywords=None, senders=None):
    """客户端二次过滤：关键词命中主题/正文，发件人命中域名或地址。"""
    kws = [k.lower() for k in (keywords or []) if k]
    doms = [s.lower().lstrip("@") for s in (senders or []) if s]
    if not kws and not doms:
        return mails
    out = []
    for m in mails:
        blob = ("%s %s %s" % (m.get("subject") or "", m.get("from_name") or "",
                              m.get("body") or "")).lower()
        addr = (m.get("from_addr") or "").lower()
        hit_kw = any(k in blob for k in kws)
        hit_sender = bool(doms) and any(d in addr for d in doms)
        if hit_kw or hit_sender:
            out.append(m)
    return out


# ══════════════════════════════════════════════════════════════════════════════
# IMAP 通道
# ══════════════════════════════════════════════════════════════════════════════
class ImapSource:
    name = "imap"
    label = "IMAP（imap.gmail.com:993，应用专用密码）"
    STATE_FILE = os.path.join(DATA_DIR, "mail_state.json")

    def available(self):
        try:
            accounts.get_account(ACCOUNT_NAME)
        except accounts.AccountError as exc:
            return False, str(exc)
        return True, "就绪"

    # -- 增量游标：UID 在邮箱内单调递增，记下来下次只取新的 -----------------
    def _load_state(self):
        try:
            with open(self.STATE_FILE, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {}

    def _save_state(self, state):
        try:
            ensure_data_dir()
            with open(self.STATE_FILE, "w", encoding="utf-8") as fh:
                json.dump(state, fh, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _connect(self, cred):
        conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=60)
        conn.login(cred["username"], cred["password"])
        # readonly=True → EXAMINE，只读打开，不落 \Seen
        conn.select("INBOX", readonly=True)
        return conn

    def fetch(self, since_days=90, limit=80, keywords=None, senders=None, since_uid=None,
              headers_only=False):
        cred = accounts.get_credential(ACCOUNT_NAME)
        since = datetime.datetime.now() - datetime.timedelta(days=max(1, int(since_days)))
        criteria = '(SINCE "%s")' % since.strftime("%d-%b-%Y")

        state = self._load_state()
        last_uid = since_uid
        if last_uid is None:
            last_uid = (state.get("imap") or {}).get("last_uid")

        conn = None
        try:
            conn = self._connect(cred)
            if last_uid is not None:
                # 有游标：只要比上次新的（UID 单调递增）；last_uid=0 表示全量重扫
                typ, data = conn.uid("SEARCH", None, "UID", "%d:*" % (int(last_uid) + 1))
            else:
                typ, data = conn.uid("SEARCH", None, criteria)
            if typ != "OK":
                raise MailSourceError("IMAP 搜索失败：%s" % data)
            uids = [u.decode() for u in (data[0] or b"").split() if u.strip() != b""]
            uids = [u for u in uids if not last_uid or int(u) > int(last_uid)]
            if not uids:
                return []
            uids = uids[-int(limit):]

            # 第一轮：一次拿全部邮件大小（极轻量），避免后面被大附件拖死
            sizes = {}
            try:
                typ, payload = conn.uid("FETCH", ",".join(uids), "(RFC822.SIZE)")
                if typ == "OK":
                    for item in payload or []:
                        if not isinstance(item, tuple) or len(item) < 2:
                            continue
                        meta = item[0].decode("utf-8", "replace")
                        uidm = re.search(r"UID (\d+)", meta)
                        szm = re.search(r"RFC822.SIZE (\d+)", meta)
                        if uidm and szm:
                            sizes[int(uidm.group(1))] = int(szm.group(1))
            except Exception:
                sizes = {}

            MAX_BODY = 1_500_000        # 超过这个大小基本带大附件，只取头部
            BATCH = 8
            mails = []
            max_uid = int(uids[-1])
            for start in range(0, len(uids), BATCH):
                batch = uids[start:start + BATCH]
                # 大的只要头部，小的要全文
                small = [u for u in batch if sizes.get(int(u), 0) <= MAX_BODY]
                big = [u for u in batch if sizes.get(int(u), 0) > MAX_BODY]
                groups = []
                if headers_only:
                    groups.append((batch, "(BODY.PEEK[HEADER])"))
                else:
                    groups.append((small, "(BODY.PEEK[])"))
                    groups.append((big, "(BODY.PEEK[HEADER])"))
                for group, spec in groups:
                    if not group:
                        continue
                    raw_items = self._fetch_batch(conn, group, spec)
                    for uid, raw in raw_items.items():
                        parsed = self._parse_raw(uid, raw, full=(spec == "(BODY.PEEK[])"))
                        if parsed:
                            mails.append(parsed)
            self._save_state({**state, "imap": {"last_uid": max_uid,
                                                 "updated_at": datetime.datetime.now().isoformat()}})
            return _filter_mails(mails, keywords, senders)
        except accounts.AccountError:
            raise
        except MailSourceError:
            raise
        except Exception as exc:
            raise MailSourceError("IMAP 取信失败：%s: %s" % (type(exc).__name__, exc)) from exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                try:
                    conn.logout()
                except Exception:
                    pass

    def _fetch_batch(self, conn, uids, spec):
        """一批 UID 一次取回。连接断了就重连一次再取剩余的。"""
        pending = list(uids)
        out = {}
        for attempt in range(2):
            if not pending:
                break
            try:
                typ, payload = conn.uid("FETCH", ",".join(pending), spec)
                if typ != "OK":
                    break
                got = set()
                for item in payload or []:
                    if not isinstance(item, tuple) or len(item) < 2:
                        continue
                    meta = item[0].decode("utf-8", "replace")
                    uidm = re.search(r"UID (\d+)", meta)
                    body = item[1]
                    if uidm and isinstance(body, (bytes, bytearray)):
                        out[int(uidm.group(1))] = bytes(body)
                        got.add(int(uidm.group(1)))
                pending = [u for u in pending if int(u) not in got]
            except Exception:
                if attempt == 0:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    try:
                        cred = accounts.get_credential(ACCOUNT_NAME)
                        conn = self._connect(cred)
                    except Exception:
                        break
                else:
                    break
        return out

    def _parse_raw(self, uid, raw, full=True):
        try:
            msg = email.message_from_bytes(raw)
        except Exception:
            return None
        subject = decode_header_value(msg.get("Subject"))
        frm = msg.get("From") or ""
        body = _extract_body(msg) if full else ""
        return {
            "source_id": uid,
            "from_name": _name_of(frm),
            "from_addr": _addr_of(frm),
            "subject": subject,
            "date": (msg.get("Date") or "").strip(),
            "body": body,
            "snippet": body[:200] or (subject or "")[:200],
            "link": "https://mail.google.com/mail/u/0/#all/%s" % uid,
            "internal_date": "",
        }


# ══════════════════════════════════════════════════════════════════════════════
# Gmail API 通道
# ══════════════════════════════════════════════════════════════════════════════
class GmailApiSource:
    name = "gmail_api"
    label = "Gmail API（OAuth 2.0，gmail.readonly）"

    def __init__(self):
        self._service = None

    # -- 可用性 -----------------------------------------------------------
    def available(self):
        if not os.path.isfile(CREDENTIALS_JSON):
            return False, ("缺少 OAuth 客户端凭据 %s —— "
                           "请在 Google Cloud Console 建项目并启用 Gmail API，"
                           "建「桌面应用」客户端后把 credentials.json 放到该路径"
                           % CREDENTIALS_JSON)
        if not os.path.isfile(TOKEN_JSON):
            return False, ("缺少已授权的 token.json —— "
                           "运行 `python tools/wool_gmail_auth.py` 完成一次浏览器授权")
        try:
            import googleapiclient  # noqa: F401
        except ImportError:
            return False, ("缺少依赖 —— 运行 "
                           "`pip install --user google-api-python-client google-auth-oauthlib "
                           "google-auth-httplib2`")
        return True, "就绪"

    # -- 鉴权 -------------------------------------------------------------
    def _load_credentials(self):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        creds = Credentials.from_authorized_user_file(TOKEN_JSON, GMAIL_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_JSON, "w", encoding="utf-8") as fh:
                fh.write(creds.to_json())
        return creds

    def service(self):
        if self._service is None:
            from googleapiclient.discovery import build
            self._service = build("gmail", "v1", credentials=self._load_credentials(),
                                  cache_discovery=False)
        return self._service

    def build_q(self, since_days=90, keywords=None, senders=None):
        """拼 Gmail 搜索语法。q 在 gmail.metadata 范围下不可用，这里固定用 gmail.readonly。"""
        parts = []
        if since_days:
            parts.append("newer_than:%dd" % max(1, int(since_days)))
        for s in (senders or []):
            s = (s or "").strip().lstrip("@")
            if s:
                parts.append("(from:%s OR to:%s)" % (s, s))
        if keywords:
            kw = " OR ".join('"%s"' % k.strip() for k in keywords if k and k.strip())
            if kw:
                parts.append("{%s}" % kw)
        return " ".join(parts)

    # -- 取信 -------------------------------------------------------------
    def fetch(self, since_days=90, limit=80, keywords=None, senders=None, since_uid=None,
              headers_only=False):
        ok, why = self.available()
        if not ok:
            raise MailSourceError("Gmail API 通道不可用：%s" % why)
        svc = self.service()
        q = self.build_q(since_days, keywords, senders)
        try:
            listing = svc.users().messages().list(userId="me", q=q, maxResults=int(limit)).execute()
        except Exception as exc:
            raise MailSourceError("Gmail API 列表失败：%s: %s" % (type(exc).__name__, exc)) from exc
        ids = [m.get("id") for m in (listing.get("messages") or []) if m.get("id")]
        mails = []
        for mid in ids:
            try:
                msg = svc.users().messages().get(userId="me", id=mid, format="full").execute()
            except Exception:
                continue
            headers = {h.get("name", "").lower(): h.get("value", "")
                       for h in (msg.get("payload", {}).get("headers") or [])}
            frm = headers.get("from", "")
            body = _body_from_payload(msg.get("payload") or {})
            mails.append({
                "source_id": mid,
                "from_name": _name_of(frm),
                "from_addr": _addr_of(frm),
                "subject": decode_header_value(headers.get("subject", "")),
                "date": headers.get("date", ""),
                "body": body,
                "snippet": msg.get("snippet") or body[:200],
                "link": "https://mail.google.com/mail/u/0/#all/%s" % mid,
                "internal_date": str(msg.get("internalDate") or ""),
            })
        return mails


def _body_from_payload(payload):
    """Gmail API 的 payload 是嵌套结构，取正文文本。"""
    plain, rich = [], []
    stack = [payload]
    while stack:
        part = stack.pop()
        if not isinstance(part, dict):
            continue
        mime = part.get("mimeType", "")
        body = part.get("body", {}) or {}
        data = body.get("data")
        if data:
            try:
                text = base64.urlsafe_b64decode(data).decode("utf-8", "replace")
            except Exception:
                text = ""
            if mime == "text/plain":
                plain.append(text)
            elif mime == "text/html":
                rich.append(text)
        for sub in (part.get("parts") or []):
            stack.append(sub)
    body = "\n".join(plain).strip()
    if not body:
        body = html_to_text("\n".join(rich))
    return body


# ══════════════════════════════════════════════════════════════════════════════
def build_source(name="gmail_api"):
    key = (name or "").strip().lower()
    if key in ("gmail_api", "gmailapi", "api"):
        return GmailApiSource()
    if key == "imap":
        return ImapSource()
    raise MailSourceError("未知邮件源：%s" % name)


def list_sources():
    out = []
    for cls in (GmailApiSource, ImapSource):
        src = cls()
        ok, why = src.available()
        out.append({"name": src.name, "label": src.label, "available": ok, "reason": why})
    return out


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)
    return DATA_DIR


if __name__ == "__main__":
    import sys
    print(json.dumps(list_sources(), ensure_ascii=False, indent=2))
    sys.exit(0)
