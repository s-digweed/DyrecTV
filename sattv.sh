#!/data/data/com.termux/files/usr/bin/bash
# sat.tv EPG from home (Termux). Runs sattv_epg.py in direct mode over your home
# connection, then uploads SATTV_EN.xml.gz, SATTV_AR.xml.gz and sattv_ar_matches.txt
# to the DyrecTV repo. GitHub's own runners can't do this: Cloudflare refuses them.
#
# One-time setup:  pkg install python curl jq git
#                  token (Contents: read/write on DyrecTV only) in ~/.sattv_token
# Run:             bash ~/sattv.sh
set -u
REPO="s-digweed/DyrecTV"
WORK="$HOME/sattv"
TOKEN_FILE="$HOME/.sattv_token"
FILES="SATTV_EN.xml.gz SATTV_AR.xml.gz sattv_ar_matches.txt"

mkdir -p "$WORK" && cd "$WORK" || exit 1
echo "== sat.tv EPG $(date '+%Y-%m-%d %H:%M')"

[ -s "$TOKEN_FILE" ] || { echo "No token in $TOKEN_FILE - see setup"; exit 1; }
TOKEN=$(tr -d ' \r\n' < "$TOKEN_FILE")
API="https://api.github.com/repos/$REPO/contents"
AUTH=(-H "Authorization: Bearer $TOKEN" -H "Accept: application/vnd.github+json")

# 1. latest grabber from the repo, via the API (raw.githubusercontent.com can serve a stale copy
#    for several minutes after a change); keeps the old copy if the download fails
if curl -fsS -m 60 "${AUTH[@]/application\/vnd.github+json/application/vnd.github.raw}" -o sattv_epg.py.new \
        "$API/sattv_epg.py" && head -1 sattv_epg.py.new | grep -q python; then
    mv sattv_epg.py.new sattv_epg.py
else
    rm -f sattv_epg.py.new
    [ -f sattv_epg.py ] || { echo "Could not download sattv_epg.py"; exit 1; }
    echo "  (using the saved sattv_epg.py)"
fi

# 2. grab - direct mode, no browser
python3 -u sattv_epg.py --direct
rc=$?
[ $rc -eq 0 ] || echo "  grabber exit code $rc (refused or nothing new) - uploading only what was written"

# 3. upload each file that changed (GitHub contents API; same path = same raw URL)
for f in $FILES; do
    [ -s "$f" ] || continue
    [ "$f" -nt .uploaded_$f ] 2>/dev/null || [ ! -e .uploaded_$f ] || { echo "  $f: unchanged, skipped"; continue; }
    sha=$(curl -fsS -m 60 "${AUTH[@]}" "$API/$f" 2>/dev/null | jq -r '.sha // empty')
    if [ -n "$sha" ] && [ "$sha" = "$(git hash-object "$f")" ]; then
        echo "  $f: same as the repo, skipped"; touch .uploaded_$f; continue
    fi
    base64 -w0 "$f" > .b64
    jq -n --arg m "Update sat.tv EPG (home)" --rawfile c .b64 --arg s "$sha" \
        '{message:$m, content:$c} + (if $s=="" then {} else {sha:$s} end)' > .payload.json
    code=$(curl -sS -m 300 -o .resp.json -w '%{http_code}' -X PUT "${AUTH[@]}" "$API/$f" --data @.payload.json)
    if [ "$code" = "200" ] || [ "$code" = "201" ]; then
        echo "  $f: uploaded ($(du -h "$f" | cut -f1))"; touch .uploaded_$f
    else
        echo "  $f: upload FAILED (HTTP $code) $(jq -r '.message // empty' .resp.json 2>/dev/null)"
    fi
done
rm -f .b64 .payload.json .resp.json
echo "== done"
