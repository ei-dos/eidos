"""Loopback-only operator commands for the local synthetic EIDOS pilot."""
from __future__ import annotations

import argparse
import getpass
import http.cookiejar
import ipaddress
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import (
    HTTPCookieProcessor, HTTPRedirectHandler, ProxyHandler, Request, build_opener,
)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


class _LocalApi:
    def __init__(self, base_url: str):
        try:
            parsed = urlsplit(base_url)
            parsed.port
        except ValueError as exc:
            raise ValueError("operator CLI requires a valid loopback service URL") from exc
        host = parsed.hostname or ""
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if (parsed.scheme not in {"http", "https"} or not loopback
                or parsed.username is not None or parsed.password is not None
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment):
            raise ValueError("operator CLI requires a loopback service URL")
        self.base_url = base_url.rstrip("/")
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.opener = build_opener(
            ProxyHandler({}), _NoRedirect(),
            HTTPCookieProcessor(http.cookiejar.CookieJar()),
        )

    def request(self, method: str, path: str, payload: dict[str, str] | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if method in {"POST", "PUT", "PATCH", "DELETE"}:
            headers["Origin"] = self.origin
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.base_url + path, data=data, headers=headers, method=method)
        try:
            response = self.opener.open(request, timeout=5)
        except HTTPError as error:
            return error.code, None
        except (OSError, URLError, TimeoutError):
            return 503, None
        with response:
            body = response.read()
            if not body:
                return response.status, None
            try:
                return response.status, json.loads(body)
            except (UnicodeDecodeError, json.JSONDecodeError):
                return response.status, None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--operator-user", help="operator account ID; password is prompted")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("whoami", help="show the authenticated local pilot role")
    issue = commands.add_parser("issue-user", help="issue one local synthetic pilot account")
    issue.add_argument("--user-id", required=True)
    list_jobs = commands.add_parser("list-jobs", help="list one issued user's import jobs")
    list_jobs.add_argument("--target-user", required=True)
    status = commands.add_parser("job-status", help="read one issued user's import job")
    status.add_argument("--target-user", required=True)
    status.add_argument("--job-id", required=True)
    recover = commands.add_parser("recover-jobs", help="recover pending or expired import jobs")
    recover.add_argument("--target-user", required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        api = _LocalApi(args.base_url)
    except ValueError as exc:
        parser.error(str(exc))

    operator_user = args.operator_user or input("Operator user ID: ").strip()
    password = getpass.getpass("Operator password: ")
    login_status, _ = api.request(
        "POST", "/v1/session/login", {"user_id": operator_user, "password": password},
    )
    if login_status != 204:
        print(f"Local operator login failed (HTTP {login_status}).", file=sys.stderr)
        return 1

    me_status, me = api.request("GET", "/v1/session/me")
    if me_status != 200 or not isinstance(me, dict):
        print(f"Local session lookup failed (HTTP {me_status}).", file=sys.stderr)
        return 1
    if args.command == "whoami":
        print(json.dumps({"user_id": me["user_id"], "profile_id": me["profile_id"],
                          "role": me["role"]}, sort_keys=True))
        return 0
    if me.get("role") != "developer_admin":
        print("Developer Admin role required.", file=sys.stderr)
        return 3

    if args.command == "list-jobs":
        status, result = api.request(
            "GET", f"/v1/admin/jobs/{quote(args.target_user, safe='')}",
        )
    elif args.command == "job-status":
        target = quote(args.target_user, safe="")
        job_id = quote(args.job_id, safe="")
        status, result = api.request("GET", f"/v1/admin/jobs/{target}/{job_id}")
    elif args.command == "recover-jobs":
        target = quote(args.target_user, safe="")
        status, result = api.request("POST", f"/v1/admin/jobs/{target}/recover")
    else:
        new_password = getpass.getpass("New pilot password: ")
        status, result = api.request("POST", "/v1/admin/pilot-users", {
            "user_id": args.user_id, "password": new_password,
        })
        if status != 201 or not isinstance(result, dict):
            print(f"Pilot account issuance failed (HTTP {status}).", file=sys.stderr)
            return 1
        print(json.dumps({"issued_user_id": result["user_id"], "operator_role": me["role"]},
                         sort_keys=True))
        return 0

    expected_status = 202 if args.command == "recover-jobs" else 200
    if status != expected_status or not isinstance(result, dict):
        print(f"Local Admin job operation failed (HTTP {status}).", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
