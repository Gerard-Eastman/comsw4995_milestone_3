import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("127.0.0.1",6379)); s.listen()
while True:
 c,_=s.accept()
 try:
  c.sendall(b"+PONG\r\n")
  while c.recv(4096): pass
 except: pass
