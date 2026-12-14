# -*- coding: utf-8 -*-
"""异地加密备份（P2-3）。

把一代 SQLite 备份目录打成 zip，AES-256-GCM 加密后落到本地归档目录，
再（可选）复制到配置的同步目录（外置盘 / 已同步的网盘目录）——
不做任何云端上传，落点完全由用户配置。

要点：
- 密钥只存在本机 ``data/ops/offsite.key``，**绝不**跟着归档复制到同步目录；
- 文件头自带 magic + 12 字节 nonce，GCM tag 校验失败直接拒绝（防篡改/截断）；
- 优先用 cryptography 的 C 实现（几十 MB 秒级）；缺包时退回仓库内的纯 Python
  AES-GCM（``system/password/aes_gcm_pure.py``），慢但可用。
"""
import hashlib
import importlib.util
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone

import backup

BASE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(BASE))
TZ = timezone(timedelta(hours=8))
ARCHIVE_DIR = os.path.join(ROOT, "backups", "ops_offsite")
KEY_PATH = os.path.join(ROOT, "data", "ops", "offsite.key")
MAGIC = b"OPSBK1"
AAD = b"ops-backup-v1"
EXT = ".zip.enc"


def now_iso():
    return datetime.now(TZ).isoformat(timespec="seconds")


def config():
    raw = (backup.load_config().get("offsite") or {})
    return {"enabled": bool(raw.get("enabled")),
            "sync_dir": str(raw.get("sync_dir") or "").strip(),
            "keep": int(raw.get("keep") or 7),
            "compress": int(raw.get("compress") or 6)}


def key_bytes():
    """读本机密钥；不存在就生成（32 字节，十六进制落盘，仅本机可读）。"""
    os.makedirs(os.path.dirname(KEY_PATH), exist_ok=True)
    if os.path.isfile(KEY_PATH):
        with open(KEY_PATH, "r", encoding="utf-8") as f:
            raw = f.read().strip()
        if len(raw) >= 64:
            return bytes.fromhex(raw[:64])
    key = os.urandom(32)
    with open(KEY_PATH, "w", encoding="utf-8", newline="") as f:
        f.write(key.hex())
    try:
        os.chmod(KEY_PATH, 0o600)
    except OSError:
        pass
    return key


def _cipher(key):
    """优先 C 实现的 AESGCM；没有 cryptography 时用仓库内的纯 Python 版本。"""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM(key)
    except Exception:                                          # noqa: BLE001
        path = os.path.join(ROOT, "system", "password", "aes_gcm_pure.py")
        spec = importlib.util.spec_from_file_location("_ops_pure_aesgcm", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.AESGCM(key)


def _zip_run(run_dir, compress):
    """把一代备份目录打成临时 zip，返回 zip 字节。"""
    tmp_dir = tempfile.mkdtemp(prefix="ops_offsite_")
    tmp_zip = os.path.join(tmp_dir, "payload.zip")
    try:
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=max(1, min(9, compress))) as zf:
            for base, _dirs, files in os.walk(run_dir):
                for name in files:
                    full = os.path.join(base, name)
                    rel = os.path.relpath(full, run_dir).replace(os.sep, "/")
                    zf.write(full, rel)
        with open(tmp_zip, "rb") as f:
            return f.read(), os.path.getsize(tmp_zip)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _meta_path(name):
    return os.path.join(ARCHIVE_DIR, name + ".meta.json")


def _read_meta(name):
    try:
        with open(_meta_path(name), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:                                          # noqa: BLE001
        return {}


def _write_meta(name, meta):
    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    with open(_meta_path(name), "w", encoding="utf-8", newline="") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)


def create_archive(run_id=""):
    """给某一代备份生成加密归档；成功后按 keep 轮转旧归档。"""
    name = str(run_id or "").replace("bk_", "").strip()
    if not name:
        runs = backup.list_backups(1)
        if not runs:
            return {"ok": False, "error": "没有可归档的备份，请先执行一次备份"}
        name = runs[0]["id"].replace("bk_", "")
    run_dir = os.path.join(backup.BACKUP_ROOT, name)
    if not os.path.isfile(os.path.join(run_dir, "manifest.json")):
        return {"ok": False, "error": "备份不存在或缺少 manifest"}
    with open(os.path.join(run_dir, "manifest.json"), "r", encoding="utf-8") as f:
        src_manifest = json.load(f)

    cfg = config()
    payload, zip_bytes = _zip_run(run_dir, cfg["compress"])
    key = key_bytes()
    nonce = os.urandom(12)
    blob = MAGIC + nonce + _cipher(key).encrypt(nonce, payload, AAD)

    os.makedirs(ARCHIVE_DIR, exist_ok=True)
    file_name = "bk_" + name + EXT
    out_path = os.path.join(ARCHIVE_DIR, file_name)
    tmp_path = out_path + ".tmp"
    with open(tmp_path, "wb") as f:
        f.write(blob)
    os.replace(tmp_path, out_path)

    meta = {"id": name, "file": file_name, "created_at": now_iso(),
            "bytes": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
            "source_zip_bytes": zip_bytes,
            "source_manifest": {"id": src_manifest.get("id"),
                                "ok": src_manifest.get("ok"),
                                "dbs": len(src_manifest.get("dbs") or []),
                                "verified": src_manifest.get("verified")},
            "sync": {"ok": False, "dir": "", "error": ""},
            "verified": None, "verified_at": ""}
    if cfg["sync_dir"]:
        meta["sync"] = _sync_copy(out_path, cfg["sync_dir"])
    _write_meta(file_name, meta)
    _prune(cfg["keep"])
    return {"ok": True, "at": meta["created_at"], "archive": meta}


def _sync_copy(src_path, sync_dir):
    """复制到用户的异地目录；目录不存在只记错误，不自动创建（避免写错盘）。"""
    try:
        if not os.path.isdir(sync_dir):
            return {"ok": False, "dir": sync_dir, "error": "同步目录不存在"}
        name = os.path.basename(src_path)
        dst = os.path.join(sync_dir, name)
        shutil.copy2(src_path, dst)
        meta = _read_meta(name)
        if meta:
            with open(os.path.join(sync_dir, name + ".meta.json"), "w",
                      encoding="utf-8", newline="") as f:
                json.dump(meta, f, ensure_ascii=False, indent=2)
        return {"ok": True, "dir": sync_dir, "error": "",
                "bytes": os.path.getsize(dst)}
    except Exception as exc:                                   # noqa: BLE001
        return {"ok": False, "dir": sync_dir, "error": str(exc)[:160]}


def verify_archive(file_name):
    """解密 + 校验 sha256 + zip 可读 + 读取内部 manifest（不落明文）。"""
    name = os.path.basename(str(file_name or ""))
    if not name:
        return {"ok": False, "error": "缺少归档文件名"}
    path = os.path.join(ARCHIVE_DIR, name)
    if not os.path.isfile(path):
        return {"ok": False, "error": "归档不存在"}
    try:
        with open(path, "rb") as f:
            blob = f.read()
        if not blob.startswith(MAGIC):
            return {"ok": False, "error": "不是本系统生成的加密归档"}
        nonce = blob[len(MAGIC):len(MAGIC) + 12]
        payload = _cipher(key_bytes()).decrypt(nonce, blob[len(MAGIC) + 12:], AAD)
        tmp_dir = tempfile.mkdtemp(prefix="ops_offsite_v_")
        try:
            tmp_zip = os.path.join(tmp_dir, "payload.zip")
            with open(tmp_zip, "wb") as f:
                f.write(payload)
            with zipfile.ZipFile(tmp_zip) as zf:
                entries = zf.namelist()
                bad = zf.testzip()
                inner = {}
                if "manifest.json" in entries:
                    inner = json.loads(zf.read("manifest.json").decode("utf-8"))
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
    except Exception as exc:                                   # noqa: BLE001
        return {"ok": False, "error": "解密/解包失败：%s" % str(exc)[:160]}

    meta = _read_meta(name)
    sha_ok = (not meta.get("sha256")) or meta["sha256"] == hashlib.sha256(blob).hexdigest()
    ok = not bad and sha_ok
    result = {"ok": ok, "file": name, "at": now_iso(),
              "sha256_match": sha_ok, "entries": len(entries),
              "bytes": len(blob),
              "manifest": {"id": inner.get("id"), "ok": inner.get("ok"),
                           "dbs": len(inner.get("dbs") or []),
                           "verified": inner.get("verified")}}
    if meta:
        meta["verified"] = ok
        meta["verified_at"] = result["at"]
        _write_meta(name, meta)
    return result


def list_archives(limit=20):
    if not os.path.isdir(ARCHIVE_DIR):
        return []
    out = []
    for name in sorted(os.listdir(ARCHIVE_DIR), reverse=True):
        if not name.endswith(EXT):
            continue
        path = os.path.join(ARCHIVE_DIR, name)
        if not os.path.isfile(path):
            continue
        meta = _read_meta(name)
        out.append({"file": name, "id": meta.get("id") or name[len("bk_"):-len(EXT)],
                    "created_at": meta.get("created_at") or "",
                    "bytes": meta.get("bytes") or os.path.getsize(path),
                    "sha256": meta.get("sha256") or "",
                    "verified": meta.get("verified"),
                    "verified_at": meta.get("verified_at") or "",
                    "sync": meta.get("sync") or {},
                    "source": meta.get("source_manifest") or {}})
        if len(out) >= int(limit):
            break
    return out


def archive_path(file_name):
    """下载用：只接受归档目录下真实存在的 .zip.enc，防路径穿越。"""
    name = os.path.basename(str(file_name or ""))
    if not name.endswith(EXT):
        return None
    path = os.path.join(ARCHIVE_DIR, name)
    return path if os.path.isfile(path) else None


def _prune(keep):
    """只轮转本模块生成的 .zip.enc（含 meta），不碰同步目录里的其他文件。"""
    if keep <= 0 or not os.path.isdir(ARCHIVE_DIR):
        return
    names = sorted((n for n in os.listdir(ARCHIVE_DIR) if n.endswith(EXT)),
                   reverse=True)
    for name in names[keep:]:
        for path in (os.path.join(ARCHIVE_DIR, name), _meta_path(name)):
            try:
                os.remove(path)
            except OSError:
                pass
