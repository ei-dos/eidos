"""Local EIDOS operator CLI. Uses the existing authenticated HTTP API, never SQL."""
from __future__ import annotations
import argparse
import base64
import getpass
import hashlib
import json
import sys
from datetime import date
from http.cookiejar import CookieJar
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import UUID

class OperatorError(RuntimeError):
    pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

class LocalOperatorClient:
    def __init__(self, port: int):
        if not 1 <= port <= 65535:
            raise OperatorError("Invalid local port.")
        self.origin = f"http://127.0.0.1:{port}"
        self.opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(CookieJar()))

    def request(self, method: str, path: str, body: dict | None = None):
        if not path.startswith("/v1/") or path.startswith("//"):
            raise OperatorError("Invalid operator route.")
        headers = {"Origin": self.origin, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        try:
            with self.opener.open(Request(self.origin + path, method=method, data=data, headers=headers), timeout=30) as response:
                return None if response.status == 204 else json.load(response)
        except HTTPError as exc:
            raise OperatorError(f"Operator API denied or failed (HTTP {exc.code}).") from None
        except (URLError, TimeoutError, ValueError):
            raise OperatorError("The local EIDOS operator API is unavailable.") from None

def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--port", type=int, default=8000, help="Local loopback API port")
    p.add_argument("--operator", required=True, help="Issued developer operator account ID")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("issue", help="Issue an ordinary pilot account").add_argument("user_id")
    for name in ("list", "recover"):
        sub.add_parser(name).add_argument("user_id")
    for name in ("status", "retry", "cancel", "delete", "finalize"):
        command=sub.add_parser(name)
        command.add_argument("user_id")
        command.add_argument("job_id",type=UUID)
        if name in {"cancel","delete"}:
            command.add_argument("--confirm",required=True,help="Exact target user ID; required for this operation")
        if name=="finalize":
            command.add_argument("--start",type=date.fromisoformat,required=True)
            command.add_argument("--end",type=date.fromisoformat,required=True)
            command.add_argument("--timezone",required=True)
    register=sub.add_parser("register",help="Register a supported local approved import file (existing API limits apply)")
    register.add_argument("user_id");register.add_argument("file",type=Path)
    register.add_argument("--idempotency-key")
    return p

def execute_action(args, request, secret=getpass.getpass):
    target = quote(args.user_id, safe="")
    base = "/v1/admin/jobs/" + target
    if args.action == "issue":
        password = secret("New user password: ")
        if password != secret("Repeat new password: "):
            raise OperatorError("Passwords do not match.")
        if len(password)<12:
            raise OperatorError("Use a password with at least 12 characters.")
        return request("POST","/v1/admin/pilot-users",{"user_id":args.user_id,"password":password})
    if args.action=="register":
        # Same single-file API contract as the former Admin UI; no raw SQL.
        if not args.file.is_file() or args.file.stat().st_size>12000:
            raise OperatorError("File does not fit the existing approved import API limit (12000 bytes).")
        data=args.file.read_bytes()
        if not data or len(data)>12000: raise OperatorError("File is empty or exceeds the approved import API limit.")
        key=args.idempotency_key or hashlib.sha256(args.file.name.encode()+b"\0"+data).hexdigest()
        return request("POST","/v1/admin/jobs",{"target_user_id":args.user_id,"filename":args.file.name,"content_base64":base64.b64encode(data).decode(),"idempotency_key":key})
    if args.action=="list": return request("GET",base,None)
    if args.action=="recover": return request("POST",base+"/recover",None)
    job=base+"/"+str(args.job_id)
    if args.action=="status": return request("GET",job,None)
    if args.action in {"cancel","delete"} and args.confirm!=args.user_id:
        raise OperatorError("Confirmation must match the exact target user ID.")
    if args.action=="delete": return request("DELETE",job,None)
    if args.action=="finalize":
        if args.start>args.end:raise OperatorError("Invalid date range.")
        return request("POST",job+"/finalize",{"start_date":args.start.isoformat(),"end_date":args.end.isoformat(),"timezone_name":args.timezone})
    return request("POST",job+"/"+args.action,None)

def main(argv=None):
    args=parser().parse_args(argv)
    try:
        client=LocalOperatorClient(args.port)
        client.request("POST","/v1/session/login",{"user_id":args.operator,"password":getpass.getpass("Operator password: ")})
        try:
            result=execute_action(args,client.request)
            print(json.dumps(result if result is not None else {"status":"ok"}, ensure_ascii=False, indent=2))
        finally:
            client.request("POST","/v1/session/logout",None)
    except (OperatorError,OSError) as exc:
        print(str(exc) if isinstance(exc,OperatorError) else "Unable to read the requested local file.",file=sys.stderr)
        return 1
    return 0

if __name__=="__main__":
    raise SystemExit(main())
