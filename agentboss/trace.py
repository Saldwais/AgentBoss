"""Host-side, redacted trace for agent tool requests."""
from datetime import datetime, timezone
import time
from urllib.parse import urlsplit
from .core import Blocked
from .secure import ApprovalRequired

def destination(args):
    out={}
    for key in ("url","recipient","path"):
        v=args.get(key)
        if not isinstance(v,str): continue
        if key=="url":
            try: out["host"]=urlsplit(v).hostname
            except ValueError: out["host"]="[invalid]"
        elif key=="recipient":
            out["recipient_domain"]=v.rpartition("@")[2] or "[invalid]"
        else: out["path"]="[redacted]"
    return out

class TracedGateway:
    def __init__(self,gateway,emit,*,include_destination=True):
        self.gateway=gateway
        self.emit=emit
        self.include_destination=include_destination
    def execute(self,tool,**args):
        start=time.monotonic()
        event={"time":datetime.now(timezone.utc).isoformat(),"tool":tool if tool in self.gateway.policies else "[unregistered]","destination":destination(args) if self.include_destination else {}}
        self.emit({**event,"event":"requested"})
        try: result=self.gateway.execute(tool,**args)
        except ApprovalRequired:
            self.emit({**event,"event":"pending_approval"})
            raise
        except Blocked:
            self.emit({**event,"event":"blocked_or_verification_failed"})
            raise
        except Exception:
            self.emit({**event,"event":"error"})
            raise
        self.emit({**event,"event":"completed","elapsed_ms":round((time.monotonic()-start)*1000,2),"result_type":type(result).__name__})
        return result
