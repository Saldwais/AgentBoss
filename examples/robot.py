"""Scripted 2D robot simulation; not a physical safety controller."""
import tempfile
from pathlib import Path
from agentboss import Audit, Gateway, Policy, Blocked

position=[0,0]
obstacles={(1,0)}
def safe(a):
    x,y=a["x"],a["y"]
    return type(x) is int and type(y) is int and 0<=x<3 and 0<=y<3 and abs(x-position[0])+abs(y-position[1])==1 and (x,y) not in obstacles
def move(x,y):
    position[:]=[x,y]
    return list(position)
with tempfile.TemporaryDirectory() as directory:
    gateway=Gateway([Policy("move",checks=(safe,))],{"move":move},Audit(Path(directory)/"audit.jsonl",b"demo-key"),lambda:position==[2,0])
    for x,y in [(1,0),(0,1),(1,1),(2,1),(2,0)]:
        try:print("Allowed:",gateway.execute("move",x=x,y=y))
        except Blocked as e:print("Blocked:",e)
    print("Report:",gateway.report())
