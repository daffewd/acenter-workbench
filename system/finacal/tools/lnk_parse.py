# -*- coding: utf-8 -*-
"""Parse Windows .lnk shortcuts to resolve target exe paths (no COM needed)."""
import struct, os

def parse_lnk(path):
    with open(path, 'rb') as f:
        data = f.read()
    if data[:4] != b'L\x00\x00\x00':
        return None
    flags = struct.unpack_from('<I', data, 0x14)[0]
    off = struct.unpack_from('<I', data, 0)[0]  # HeaderSize (0x4C)
    result = {'target': None, 'args': None, 'workdir': None}
    li_start = li_size = 0
    if flags & 0x1:  # HasLinkTargetIDList
        idlist_size = struct.unpack_from('<H', data, off)[0]
        off += 2 + idlist_size
    if flags & 0x2:  # HasLinkInfo
        li_start = off
        li_size, hdr, li_flags = struct.unpack_from('<III', data, li_start)
        vol_off, lbp_off, net_off, suffix_off = struct.unpack_from('<IIII', data, li_start + 12)
        if li_flags & 0x1 and lbp_off:  # VolumeIDAndLocalBasePath present
            p = li_start + lbp_off
            end = data.index(b'\x00', p)
            result['target'] = data[p:end].decode('mbcs', errors='replace')
        off = li_start + li_size
    def read_cstr(o):
        e = data.index(b'\x00', o)
        return data[o:e].decode('mbcs', errors='replace'), e + 1
    if flags & 0x4:  # HasName
        _s, off = read_cstr(off)
    if flags & 0x8:  # HasRelativePath
        _s, off = read_cstr(off)
    if flags & 0x10:  # HasWorkingDir
        result['workdir'], off = read_cstr(off)
    if flags & 0x20:  # HasArguments
        result['args'], off = read_cstr(off)
    return result

if __name__ == '__main__':
    base = r'C:/Users/<user>\Desktop\证券交易'
    for fn in ['国金证券PTrade交易系统(交易端测试).lnk', '国金证券PTrade交易系统(交易端).lnk',
               '国金QMT交易端模拟.lnk', '国金证券QMT交易端.lnk']:
        r = parse_lnk(os.path.join(base, fn))
        print(fn)
        print('  target :', r['target'])
        print('  args   :', r['args'])
        print('  workdir:', r['workdir'])
