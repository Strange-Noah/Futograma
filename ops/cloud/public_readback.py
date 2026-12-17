"""Bounded public readback for release rehearsals, no credentials or browser."""
from hashlib import sha256
import json
from pathlib import Path
from urllib.request import Request, urlopen

from squad_pipeline.cloud.release_gate import verify_frontend

SITE = "https://strange-noah.github.io/Futograma/"


def check_site(manifest_bytes, browser):
    manifest = json.loads(manifest_bytes)
    v = manifest["version"]
    # Only internal consistency. Compare the returned identity with private refs separately.
    snapshot = dict(current=dict(code_commit=v["code_commit"], version=v["data_version"],
                                 database=dict(sha256=v["sqlite_sha256"])))
    receipt = verify_frontend(manifest, snapshot, v["data_commit"], v["code_commit"], browser)
    data = json.loads(browser)
    clubs = data["clubs"]
    if (manifest.get("acceptance_dataset") is not False or len(clubs) != 6
            or len({c["club_id"] for c in clubs}) != 6):
        raise ValueError("PUBLIC_SCOPE")
    for c in clubs:
        if not c["players"] or not all(str(p["player_id"]) in data["players"] for p in c["players"]):
            raise ValueError("PUBLIC_TEAM_REFERENCES")
    return dict(receipt, data_version=v["data_version"], clubs=len(clubs))


def main():
    def read(name, limit):
        req = Request(SITE + name, headers={"Cache-Control": "no-cache"})
        with urlopen(req, timeout=15) as response:
            if response.geturl() != SITE + name or response.status != 200:
                raise ValueError("UNEXPECTED_PUBLIC_RESPONSE")
            content = response.read(limit + 1)
        if not content or len(content) > limit:
            raise ValueError("UNEXPECTED_SIZE")
        return content

    manifest = read("data/manifest.json", 2000000)
    browser = read("data/browser.json", 64000000)
    result = check_site(manifest, browser)
    print("PUBLIC_READBACK", json.dumps(result, sort_keys=True), flush=True)
    root = Path(__file__).resolve().parents[2] / "web"
    for name in ("index.html", "app.js", "style.css"):
        live = read(name, 4000000)
        print("PUBLIC_WEB", name, sha256(live).hexdigest(), live == (root / name).read_bytes())


if __name__ == "__main__":
    main()
