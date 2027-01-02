"""Refresh a library file's checksum after its page was swapped."""
import hashlib,struct,sys
f=open(sys.argv[1],'r+b'); ck=struct.unpack('<Q',f.read(80)[72:80])[0]; f.seek(0); h=hashlib.md5(); n=ck
while n: b=f.read(min(n,1<<22)); h.update(b); n-=len(b)
f.seek(ck); f.write(h.digest()); print('checksum refreshed')
