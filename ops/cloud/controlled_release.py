"""Offline gate for a proposed release receiver. No network, tokens or publication.

Trusted callers must supply independently acquired git/event facts and a pinned
OpenSSH allowed_signers file. Requests are data, never a source of trust.
"""
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile

from squad_pipeline.cloud.release_gate import require_ci, verify_frontend

REPO = "Strange-Noah/Futograma-data"
CONTROL = "refs/heads/release-control"
REQUEST = "release/request.json"
SIGNATURE = "release/request.sig"
NAMESPACE = "futograma-release-v1"
FIELDS = frozenset("""
    schema repo ref before operation issued expires production base_sqlite
    source source_head sqlite software tree ci pages_code site_before active_before
""".split())


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def hex_id(value, size=40):
    return (type(value) is str and re.fullmatch("[0-9a-f]{%d}" % size, value)
            and value != "0" * size)


def canonical(obj):
    return (json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n").encode()


def parse(raw):
    check(type(raw) is bytes and 0 < len(raw) <= 4096, "request size")
    obj = json.loads(raw)
    check(type(obj) is dict and set(obj) == FIELDS and raw == canonical(obj), "canonical schema")
    check(obj["schema"] == NAMESPACE and obj["repo"] == REPO and obj["ref"] == CONTROL, "scope")
    for k in ("before", "production", "source_head", "software", "tree", "pages_code", "site_before", "active_before"):
        check(hex_id(obj[k]), k)
    for k in ("base_sqlite", "sqlite"):
        check(hex_id(obj[k], 64), k)
    for k in ("ci", "issued", "expires"):
        check(type(obj[k]) is int and obj[k] > 0, k)
    check(0 < obj["expires"] - obj["issued"] <= 3600, "approval lifetime")
    check(obj["pages_code"] == obj["software"], "split pin")
    op = obj["operation"]
    check(op in ("promote", "rollback", "site"), "operation")
    if op == "promote":
        check(type(obj["source"]) is str and
              re.fullmatch(r"acceptance/[a-z0-9][a-z0-9_-]{0,99}", obj["source"]), "candidate ref")
    else:
        check(obj["source"] == "main" and obj["source_head"] == obj["production"], "main source")
        if op == "site":
            check(obj["sqlite"] == obj["base_sqlite"], "transport scope")
    return obj


def verify_signed(raw, signature, trusted_signers: Path, pinned_digest):
    """The digest is installed independently in the reviewed receiver."""
    obj = parse(raw)
    keys = trusted_signers.read_bytes()
    check(hashlib.sha256(keys).hexdigest() == pinned_digest, "trust anchor")
    check(type(signature) is bytes and 0 < len(signature) <= 4096, "signature size")
    with tempfile.TemporaryDirectory() as folder:
        sig = Path(folder) / "signature"
        trust = Path(folder) / "allowed_signers"
        sig.write_bytes(signature)
        trust.write_bytes(keys)
        result = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(trust), "-I", "release-owner",
             "-n", NAMESPACE, "-s", str(sig)],
            input=raw, capture_output=True, timeout=10, check=False)
        check(result.returncode == 0, "independent approval")
    return obj


@dataclass(frozen=True)
class Push:
    repository: str
    ref: str
    event: str
    attempt: int
    before: str
    after: str
    live_control: str
    parents: tuple
    forced: bool
    created: bool
    deleted: bool


def check_push(event, before_tree, after_tree, raw, signature):
    """Maps are complete, flattened git trees, path -> (mode, type, git SHA-1)."""
    check((event.repository, event.ref, event.event, event.attempt) == (REPO, CONTROL, "push", 1)
          and event.forced is event.created is event.deleted is False, "event")
    check(hex_id(event.after) and event.after == event.live_control
          and event.before != event.after and event.parents == (event.before,), "ancestry")
    changes = {p for p in before_tree.keys() | after_tree.keys()
               if before_tree.get(p) != after_tree.get(p)}
    check(changes == {REQUEST, SIGNATURE}, "request-only commit")
    for path, data in ((REQUEST, raw), (SIGNATURE, signature)):
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
        check(after_tree.get(path) == ("100644", "blob", blob), "input substitution")


def plan(raw, signature, trust, digest, *, event, before_tree, after_tree, now,
         production, source, site_head, active_head, software, tree, ci_response, consumed):
    """Evaluate a new request under the data lock. Return arguments only."""
    req = verify_signed(raw, signature, trust, digest)
    check_push(event, before_tree, after_tree, raw, signature)
    check(type(now) is int and req["before"] == event.before and req["issued"] <= now < req["expires"], "replayed or expired")
    check(hashlib.sha256(raw).hexdigest() not in consumed, "request already claimed")
    base_head, base = production
    source_head, candidate = source
    check(base_head == req["production"] and base["current"]["database"]["sha256"] == req["base_sqlite"]
          and site_head == req["site_before"] and active_head == req["active_before"], "stale authority")
    check(source_head == req["source_head"], "stale source")
    op = req["operation"]
    if op == "promote":
        check(candidate["previous"] == base["current"]
              and candidate["generation"] == base["generation"] + 1, "candidate lineage")
    else:
        check(candidate == base, "production source")
    target = candidate["previous" if op == "rollback" else "current"]
    check(target and target["database"]["sha256"] == req["sqlite"]
          and target["code_commit"] == software == req["software"]
          and tree == req["tree"], "target")
    runs = ci_response["workflow_runs"]
    check(len(runs) == ci_response["total_count"] and require_ci(runs, software) == req["ci"], "exact CI")
    if op == "site":
        return None
    return ("python", "-m", "ops.cloud.release_ops", "--operation", op,
            "--source-ref", req["source"], "--expected-source-head", source_head,
            "--expected-production-head", base_head, "--expected-sqlite-sha256", req["sqlite"])


def verify_transition(req, before, after, parents):
    """Read back the actual main pointer before enabling the independent pin."""
    head, pointer = after
    check(hex_id(head), "head")
    if req["operation"] == "site":
        check(head == req["production"] and before == pointer, "site changed data")
    else:
        check(head != req["production"] and parents == (req["production"],)
              and pointer["current"]["parent_head"] == req["production"]
              and pointer["previous"] == before["current"]
              and pointer["generation"] == before["generation"] + 1, "lost recovery")
    check(pointer["current"]["database"]["sha256"] == req["sqlite"]
          and pointer["current"]["code_commit"] == req["software"], "published target")


def pages_pin(raw, signature, trust, digest, *, activation, pointer_head, pointer,
              manifest, browser, is_ancestor):
    """Only for the protected active record. Expiry limits admission, not daily reads.

    activation is (published head, pointer, git parents, prior pointer). Caller
    fetches these from verified main history, never from request-controlled files.
    """
    req = verify_signed(raw, signature, trust, digest)
    return _resolve_pin(req, activation, pointer_head, pointer, is_ancestor, (manifest, browser))


def _resolve_pin(req, activation, pointer_head, pointer, is_ancestor, transport):
    head, published, parents, prior = activation
    check(prior["current"]["database"]["sha256"] == req["base_sqlite"], "activation base")
    verify_transition(req, prior, (head, published), parents)
    check(is_ancestor(head, pointer_head), "detached activation")
    check(pointer["current"]["code_commit"] == req["software"], "active software")
    if transport is not None:
        manifest, browser = transport
        verify_frontend(manifest, pointer, pointer_head, req["pages_code"], browser)
    return req["software"]


def read_control_objects(repo: Path, payload, *, event_name, attempt, runner_sha, live_control):
    """Inspect objects in an isolated bare fetch, without checkout or filters.

    The protected receiver supplies the original push payload plus runner context
    and independently refreshes the remote head. Never use a submitted diff.
    """
    before, after = payload["before"], payload["after"]
    check(hex_id(before) and hex_id(after) and after == runner_sha == live_control, "control tip")

    def git(*args):
        return subprocess.check_output(
            ["git", "--no-replace-objects", "-C", str(repo), *args], timeout=20)

    def tree(sha):
        rows = {}
        for line in git("ls-tree", "-rz", "--full-tree", sha).split(b"\0"):
            if not line:
                continue
            meta, path = line.split(b"\t", 1)
            name = path.decode("utf-8")
            check(name not in rows, "duplicate path")
            rows[name] = tuple(meta.decode("ascii").split())
        return rows

    def read_input(path):
        mode, kind, oid = new[path]
        check((mode, kind) == ("100644", "blob") and hex_id(oid), "regular file required")
        check(0 < int(git("cat-file", "-s", oid)) <= 4096, "object size")
        return git("cat-file", "blob", oid)

    parents = tuple(line[7:].decode("ascii") for line in
                    git("cat-file", "commit", after).split(b"\n\n", 1)[0].splitlines()
                    if line.startswith(b"parent "))
    event = Push(payload["repository"]["full_name"], payload["ref"], event_name, attempt,
                 before, after, live_control, parents, payload["forced"], payload["created"], payload["deleted"])
    old, new = tree(before), tree(after)
    raw, sig = read_input(REQUEST), read_input(SIGNATURE)
    check_push(event, old, new, raw, sig)
    return raw, sig, dict(event=event, before_tree=old, after_tree=new)


def read_active(record, trusted_signers, digest, *, pointer_head, pointer,
                load_snapshot, is_ancestor, transport=None):
    """Resolve the active pin using trusted data history and optional Pages bytes.

    Fetch record by the protected active ref, never from the incoming request.
    load_snapshot(commit) returns (pointer, parent SHAs) from production history.
    """
    check(type(record) is bytes and 0 < len(record) <= 16384, "active record size")
    bundle = json.loads(record)
    check(type(bundle) is dict and set(bundle) == {"request", "signature", "activated"}
          and canonical(bundle) == record and hex_id(bundle["activated"])
          and type(bundle["signature"]) is str and hex_id(pointer_head), "active record")
    raw, sig = canonical(bundle["request"]), bundle["signature"].encode("ascii")
    req = verify_signed(raw, sig, trusted_signers, digest)
    head = bundle["activated"]
    published, parents = load_snapshot(head)
    prior, _ = load_snapshot(req["production"])
    return _resolve_pin(req, (head, published, parents, prior), pointer_head, pointer, is_ancestor, transport)
