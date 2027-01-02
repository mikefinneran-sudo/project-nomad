"""Describe the cluster that holds a library file's front page."""
import struct,sys
def info(path):
    f=open(path,'rb'); h=f.read(80)
    magic,maj,mi=struct.unpack('<IHH',h[:8]); ec,cc=struct.unpack('<II',h[24:32]); pp,tp,cp,mp=struct.unpack('<QQQQ',h[32:64]); main,_,ck=struct.unpack('<IIQ',h[64:80])
    f.seek(pp); ptr=struct.unpack(f'<{ec}Q',f.read(8*ec)); f.seek(cp); cl=struct.unpack(f'<{cc}Q',f.read(8*cc))
    def dirent(i):
        f.seek(ptr[i]); b=f.read(600); mt,pl,ns,rev=struct.unpack('<HBcI',b[:8])
        if mt==0xffff: return dict(red=struct.unpack('<I',b[8:12])[0],ns=ns,path=b[12:].split(b'\0')[0])
        c,bl=struct.unpack('<II',b[8:16]); return dict(c=c,b=bl,ns=ns,path=b[16:].split(b'\0')[0])
    d=dirent(main)
    while 'red' in d: d=dirent(d['red'])
    s=cl[d['c']]; ends=sorted(list(cl)+[pp,tp,cp,ck]+list(ptr)); e=next(x for x in ends if x>s)
    f.seek(s); raw=f.read(e-s); return dict(ver=(maj,mi),entries=ec,clusters=cc,entry=d,start=s,end=e,size=e-s,kind=raw[0],ck=ck,raw=raw)
if __name__=='__main__':
    i=info(sys.argv[1]); i['raw']=i['raw'][:8]; print(i)
