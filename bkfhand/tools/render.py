import glob
import json
import sys
import time
from pathlib import Path

captures, out, title, folder = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4]
requests = [json.loads(Path(f).read_text()) for f in sorted(glob.glob(str(captures / "*.json")))]
d = next(r for r in requests if r.get("system") and r.get("tools"))
billing = [b["text"] for b in d["system"] if b["text"].startswith("x-anthropic-billing")]
blocks = [b["text"] for b in d["system"] if not b["text"].startswith("x-anthropic-billing")]
version = billing[0].split("cc_version=")[1].split(";")[0] if billing else "unknown"
lines = [f"# {title}", "",
         f"Captured {time.strftime('%Y-%m-%d')} with Claude Code {version} from an interactive session started in `{folder}`, "
         f"before the first reply. Model `{d['model']}`.", "",
         "Three parts, in the order the model receives them: the system prompt, the tool descriptions "
         "(prose only, input schemas left out), and the context injected with the first message.", "",
         "## 1. System prompt", ""]
for b in blocks:
    lines += ["````text", b.strip(), "````", ""]
lines += ["## 2. Tool descriptions", ""]
for t in d.get("tools", []):
    lines += [f"### {t['name']}", "", "````text", (t.get("description") or "(no description)").strip(), "````", ""]
lines += ["## 3. Context injected with the first message", "", "The probe message typed by the capture is left out.", ""]
for m in d["messages"]:
    content = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
    for b in content:
        text = (b.get("text") or "").strip()
        if text and text != "olá":
            lines += [f"Role `{m['role']}`:", "", "````text", text, "````", ""]
out.write_text("\n".join(lines))
size = sum(len(b) for b in blocks) + len(json.dumps(d["tools"])) + len(json.dumps(d["messages"], ensure_ascii=False))
print(f"{out}: {len(d['tools'])} tools, about {size} characters sent")
