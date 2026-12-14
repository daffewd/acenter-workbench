# -*- coding: utf-8 -*-
"""纯 Python 实现的 AES-GCM（NIST SP 800-38D），零第三方依赖。

用途：本应用在没有 `cryptography` 的运行环境中兜底，保证服务始终可启动。
接口与 cryptography 的 `hazmat.primitives.ciphers.aead.AESGCM` 完全一致：

    AESGCM(key).encrypt(nonce, data, aad) -> bytes   # 密文 + 16 字节 tag
    AESGCM(key).decrypt(nonce, data, aad) -> bytes   # 校验失败抛 ValueError

支持 AES-128 / AES-192 / AES-256（由 key 长度决定）。
实现已用 GCM 官方测试向量（McGrew & Viega, Test Case 3 / 14 / 15）自检，见文件末尾 __main__。

注意：GHASH 采用逐比特移位实现，只适用于本应用这种几十字节的小报文，
不要拿去加密大文件（性能极差）。有 cryptography 时会优先使用官方实现。
"""

# ------------------------------------------------------------------ AES 基础表
def _build_tables():
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x ^= ((x << 1) ^ (0x11B if x & 0x80 else 0)) & 0xFF
    for i in range(255, 512):
        exp[i] = exp[i - 255]

    sbox = [0] * 256
    sbox[0] = 0x63
    for i in range(1, 256):
        inv = exp[255 - log[i]]
        s = inv
        for _ in range(4):
            inv = ((inv << 1) | (inv >> 7)) & 0xFF
            s ^= inv
        sbox[i] = s ^ 0x63
    return sbox


_SBOX = _build_tables()
_R = 0xE1 << 120          # GCM 归约多项式 x^128+x^7+x^2+x+1 的反射表示


def _xtime(a):
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x1B) & 0xFF
    return a


# ------------------------------------------------------------------ 密钥扩展
def _expand_key(key):
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]                       # RotWord
            t = [_SBOX[b] for b in t]               # SubWord
            t[0] ^= rcon                            # Rcon
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            t = [_SBOX[b] for b in t]
        w.append([w[i - nk][j] ^ t[j] for j in range(4)])
    return [sum(w[4 * r:4 * r + 4], []) for r in range(nr + 1)]


def _add_round_key(s, rk):
    return [s[i] ^ rk[i] for i in range(16)]


def _sub_shift_rows(s):
    """SubBytes + ShiftRows（state 按列存储：s[0..3] 为第 0 列）。"""
    t = [_SBOX[b] for b in s]
    return [t[0], t[5], t[10], t[15],
            t[4], t[9], t[14], t[3],
            t[8], t[13], t[2], t[7],
            t[12], t[1], t[6], t[11]]


def _mix_columns(s):
    out = [0] * 16
    for c in range(4):
        a0, a1, a2, a3 = s[4 * c:4 * c + 4]
        out[4 * c + 0] = _xtime(a0) ^ (_xtime(a1) ^ a1) ^ a2 ^ a3
        out[4 * c + 1] = a0 ^ _xtime(a1) ^ (_xtime(a2) ^ a2) ^ a3
        out[4 * c + 2] = a0 ^ a1 ^ _xtime(a2) ^ (_xtime(a3) ^ a3)
        out[4 * c + 3] = (_xtime(a0) ^ a0) ^ a1 ^ a2 ^ _xtime(a3)
    return out


def _encrypt_block(rk, block):
    nr = len(rk) - 1
    s = _add_round_key(list(block), rk[0])
    for r in range(1, nr):
        s = _mix_columns(_sub_shift_rows(s))
        s = _add_round_key(s, rk[r])
    s = _sub_shift_rows(s)
    return bytes(_add_round_key(s, rk[nr]))


# ------------------------------------------------------------------ GCM
def _pad16(b):
    return b + b"\x00" * ((-len(b)) % 16)


def _gmul(x, y):
    """GF(2^128) 乘法（GCM 位序）。"""
    z = 0
    v = y
    for i in range(128):
        if (x >> (127 - i)) & 1:
            z ^= v
        if v & 1:
            v = (v >> 1) ^ _R
        else:
            v >>= 1
    return z


def _inc32(cb):
    return cb[:12] + ((int.from_bytes(cb[12:], "big") + 1) & 0xFFFFFFFF).to_bytes(4, "big")


class AESGCM:
    """与 cryptography 的 AESGCM 同接口（encrypt / decrypt）。"""

    def __init__(self, key: bytes):
        if len(key) not in (16, 24, 32):
            raise ValueError("AES key must be 16, 24 or 32 bytes")
        self._rk = _expand_key(bytes(key))
        self._h = int.from_bytes(_encrypt_block(self._rk, b"\x00" * 16), "big")

    # ------------------------------------------------------------ 内部
    def _ctr(self, iv, data):
        """CTR 模式加/解密（流密钥与明文逐字节异或）。"""
        out = bytearray()
        cb = iv
        for i in range(0, len(data), 16):
            cb = _inc32(cb)
            ks = _encrypt_block(self._rk, cb)
            chunk = data[i:i + 16]
            out.extend(a ^ b for a, b in zip(chunk, ks))
        return bytes(out)

    @staticmethod
    def _ghash(h, aad, ct):
        y = 0
        buf = _pad16(aad) + _pad16(ct)
        buf += (len(aad) * 8).to_bytes(8, "big") + (len(ct) * 8).to_bytes(8, "big")
        for i in range(0, len(buf), 16):
            y = _gmul(y ^ int.from_bytes(buf[i:i + 16], "big"), h)
        return y

    # ------------------------------------------------------------ 公开
    def encrypt(self, nonce: bytes, data: bytes, associated_data: bytes = None) -> bytes:
        aad = associated_data or b""
        j0 = nonce + b"\x00\x00\x00\x01" if len(nonce) == 12 else self._ghash(self._h, b"", nonce)
        ct = self._ctr(j0, data)
        tag = (self._ghash(self._h, aad, ct) ^ int.from_bytes(_encrypt_block(self._rk, j0), "big"))
        return ct + tag.to_bytes(16, "big")

    def decrypt(self, nonce: bytes, data: bytes, associated_data: bytes = None) -> bytes:
        aad = associated_data or b""
        if len(data) < 16:
            raise ValueError("ciphertext too short")
        ct, given = data[:-16], data[-16:]
        j0 = nonce + b"\x00\x00\x00\x01" if len(nonce) == 12 else self._ghash(self._h, b"", nonce)
        expected = (self._ghash(self._h, aad, ct)
                    ^ int.from_bytes(_encrypt_block(self._rk, j0), "big")).to_bytes(16, "big")
        if not _const_eq(expected, given):
            raise ValueError("authentication tag mismatch")
        return self._ctr(j0, ct)


def _const_eq(a: bytes, b: bytes) -> bool:
    if len(a) != len(b):
        return False
    d = 0
    for x, y in zip(a, b):
        d |= x ^ y
    return d == 0


# ------------------------------------------------------------------ 自检
if __name__ == "__main__":
    def hx(b):
        return b.hex().upper()

    # GCM 官方向量 Test Case 3（AES-128，64 字节明文）
    k3 = bytes.fromhex("feffe9928665731c6d6a8f9467308308")
    p3 = bytes.fromhex("d9313225f88406e5a55909c5aff5269a"
                       "86a7a9531534f7da2e4c303d8a318a72"
                       "1c3c0c95956809532fcf0e2449a6b525"
                       "b16aedf5aa0de657ba637b39")
    n3 = bytes.fromhex("cafebabefacedbaddecaf888")
    g = AESGCM(k3)
    out3 = g.encrypt(n3, p3, None)
    assert hx(out3[:-16]) == ("42831EC2217774244B7221B784D0D49C"
                              "E3AA212F2C02A4E035C17E2329ACA12E"
                              "21D514B25466931C7D8F6A5AAC84AA05"
                              "1BA30B396A0AAC973D58E091"), "TC3 ciphertext mismatch"
    assert hx(out3[-16:]) == "CC15ABCC191161501AABAB46B8FBAC85", "TC3 tag mismatch"
    assert g.decrypt(n3, out3, None) == p3

    # Test Case 14（AES-256，空明文）
    k14 = bytes.fromhex("00" * 32)
    n14 = bytes.fromhex("00" * 12)
    out14 = AESGCM(k14).encrypt(n14, b"", None)
    assert hx(out14) == "530F8AFBC74536B9A963B4F1C4CB738B", "TC14 mismatch"

    # Test Case 15（AES-256，16 字节全零明文）
    p15 = bytes.fromhex("00" * 16)
    out15 = AESGCM(k14).encrypt(n14, p15, None)
    assert hx(out15[:-16]) == "CEA7403D4D606B6E074EC5D3BAF39D18", "TC15 ct mismatch"
    assert hx(out15[-16:]) == "D0D1C8A799996BF0265B98B5D48AB919", "TC15 tag mismatch"

    print("AES-GCM self-test passed (TC3 / TC14 / TC15)")
