"""Swap the front page inside a library file, in place. zim_swap_page.py FILE NEWPAGE SAVE"""
import struct,sys
from zim_info import info
import compression.zstd as zs
def main(path,new,save=None,write=True):
    i=info(path); raw=i['raw']; assert raw[0]&15==5,'not zstd'; w=8 if raw[0]&16 else 4; f='<%d'+('Q' if w==8 else 'I')
    d=zs.ZstdDecompressor().decompress(raw[1:]); n=struct.unpack(f.replace('%d','1'),d[:w])[0]//w
    off=struct.unpack(f%n,d[:n*w]); bl=[d[off[k]:off[k+1]] for k in range(n-1)]; b=i['entry']['b']
    assert bl[b].startswith(b'<!doctype html>'); bl[b]=open(new,'rb').read()
    o=[n*w]
    for x in bl: o.append(o[-1]+len(x))
    body=struct.pack(f%n,*o)+b''.join(bl)
    best=min((zs.compress(body,level=l) for l in (19,22)),key=len); out=raw[:1]+best
    print('blobs',n-1,'room',i['size'],'new',len(out)); assert len(out)+8<=i['size'],'does not fit'
    pad=i['size']-len(out); out+=struct.pack('<II',0x184D2A50,pad-8)+b'\0'*(pad-8)  # skippable frame
    if save: open(save,'wb').write(raw)
    if write:
        with open(path,'r+b') as h: h.seek(i['start']); h.write(out)
    return i
if __name__=='__main__': main(*sys.argv[1:4])
