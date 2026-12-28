"""Handle /test, /test all and /test <id>, <id> written as a PR comment."""
import base64
import json
import os
import re
import sys
import urllib.error
import urllib.request

REPO = os.environ["REPO"]
PR = os.environ["PR"]
TOKEN = os.environ["GH_TOKEN"]
COMMENTER = os.environ["COMMENTER"]
WORKFLOW = "docker-build.yml"
MIRROR = f"pull-request/{PR}"


def api(method, path, data=None):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/{path}",
        method=method,
        data=None if data is None else json.dumps(data).encode(),
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.urlopen(req) as resp:
            body = resp.read()
            return resp.status, json.loads(body) if body else None
    except urllib.error.HTTPError as err:
        body = err.read()
        return err.code, json.loads(body) if body else None


def reply(text):
    print("reply:", text)
    api("POST", f"issues/{PR}/comments", {"body": text})


def refuse(reason):
    reply(f"@{COMMENTER} `/test` was refused: {reason}")
    sys.exit(0)


def main():
    text = os.environ["BODY"].replace("\r", "").strip()
    match = re.fullmatch(r"/test(?:[ \t]+([^\n]+))?", text, re.IGNORECASE)
    if not match or os.environ["COMMENTER_TYPE"] == "Bot":
        print("ignored: not a whole-comment command")
        return
    _, pr = api("GET", f"pulls/{PR}")
    if pr["state"] != "open":
        print("ignored: the PR is not open")
        return

    _, perm = api("GET", f"collaborators/{COMMENTER}/permission")
    writer = (perm or {}).get("permission") in ("admin", "write")
    author = str(pr["user"]["id"]) == os.environ["COMMENTER_ID"]
    if not (writer or author):
        refuse("only people with write access, or the PR's author, may use it.")

    head = pr["head"]["sha"]
    status, ref = api("GET", f"git/ref/heads/{MIRROR}")
    if status != 200:
        refuse(f"`{MIRROR}` does not exist, so this PR's commits were not approved to run.")
    if ref["object"]["sha"] != head:
        refuse(f"the newest commit `{head[:7]}` is not on `{MIRROR}` yet.")

    args = (match.group(1) or "").strip().lower()
    if not args:
        _, runs = api("GET", f"actions/workflows/{WORKFLOW}/runs?branch={MIRROR}&event=push&head_sha={head}")
        if not runs["workflow_runs"]:
            refuse(f"commit `{head[:7]}` has no push run. Push a new commit.")
        run = runs["workflow_runs"][0]
        if run["status"] != "completed":
            refuse(f"the push run of `{head[:7]}` is still working: {run['html_url']}")
        status, body = api("POST", f"actions/runs/{run['id']}/rerun")
        if status != 201:
            refuse(f"GitHub did not accept the re-run ({status}: {body}).")
        reply(f"@{COMMENTER} re-running the push run of `{head[:7]}`: {run['html_url']}")
        return

    inputs = {"sha": head}
    what = "every enabled lane"
    if args != "all":
        ids = [part for part in re.split(r"[,\s]+", args) if part]
        if any(not re.fullmatch(r"[a-z0-9-]{1,80}", i) for i in ids):
            refuse("an ID may contain only letters, digits and hyphens.")
        status, blob = api("GET", f"contents/tests/e2e/ci_matrix.json?ref={head}")
        if status != 200:
            refuse("this commit has no `tests/e2e/ci_matrix.json`.")
        matrix = json.loads(base64.b64decode(blob["content"]))
        lanes = matrix["lanes"]
        valid = sorted(
            c["id"].lower()
            for c in matrix["combinations"]
            if re.fullmatch(r"[A-Za-z0-9-]{1,80}", str(c.get("id", "")))
            and c["id"].lower() != "all"
            and c.get("status") == "automated"
            and lanes.get(c.get("lane"), {}).get("enabled") is True
            and lanes.get(c.get("lane"), {}).get("gpu") is True
        )
        unknown = [i for i in ids if i not in valid]
        if unknown:
            shown = ", ".join(f"`{v}`" for v in valid[:50])
            refuse(f"unknown ID {', '.join(f'`{u}`' for u in unknown)}. Valid IDs: {shown}")
        inputs["only"] = ",".join(ids)
        what = ", ".join(f"`{i}`" for i in ids)

    status, body = api("POST", f"actions/workflows/{WORKFLOW}/dispatches", {"ref": MIRROR, "inputs": inputs})
    if status != 204:
        refuse(f"GitHub did not start the run ({status}: {body}).")
    reply(
        f"@{COMMENTER} started a requested run of {what} on `{head[:7]}`. It does not count for merging: "
        f"https://github.com/{REPO}/actions/workflows/{WORKFLOW}?query=branch%3A{MIRROR.replace('/', '%2F')}"
    )


main()
