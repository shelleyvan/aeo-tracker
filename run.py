"""AEO tracker: ask AI answer engines the questions your customers ask, and see who they recommend.

Every prompt in prompts.txt goes to ChatGPT, Claude, Gemini, and Perplexity (with web search on).
For each answer it records whether your brand was mentioned, whether your site was cited with a link,
and which competitors were named. Results land in runs/<date>/ as raw JSON plus one summary CSV.

Usage:
  python3 run.py                       # all engines that have a key, all prompts
  python3 run.py --engines claude      # just one engine
  python3 run.py --limit 2             # quick test on the first 2 prompts

Setup: copy .env.example to .env and paste your keys. Edit config.json and prompts.txt for your brand.
"""
import argparse, csv, datetime, json, os, pathlib, re, sys, time, urllib.request

import anthropic
from google import genai
from google.genai import types as gtypes
from openai import OpenAI

HERE = pathlib.Path(__file__).parent
CONFIG = json.loads((HERE / "config.json").read_text())
BRAND = re.compile("|".join(re.escape(n) for n in [CONFIG["brand"], *CONFIG.get("brand_aliases", [])]), re.I)
DOMAIN = CONFIG["domain"]

MODELS = {
    "claude": os.environ.get("CLAUDE_MODEL", "claude-opus-5"),
    "chatgpt": os.environ.get("OPENAI_MODEL", "gpt-5.5"),
    "gemini": os.environ.get("GEMINI_MODEL", "gemini-3.8-flash"),
    "perplexity": "fast",  # Agent API preset
}
ENGINE_LABEL = {"claude": "Claude", "chatgpt": "ChatGPT", "gemini": "Gemini", "perplexity": "Perplexity"}
KEY_VAR = {"claude": "ANTHROPIC_API_KEY", "chatgpt": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY",
           "perplexity": "PERPLEXITY_API_KEY"}


def load_env(path):
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k] = v.strip()
    return out


KEYS = {**{k: os.environ[k] for k in KEY_VAR.values() if k in os.environ}, **load_env(HERE / ".env")}


def has_key(engine):
    v = KEYS.get(KEY_VAR[engine], "")
    return bool(v) and v != "PASTE_KEY_HERE"


def get_prompts():
    lines = (HERE / "prompts.txt").read_text().splitlines()
    return [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


# ---------- Engines: each returns (answer_text, cited_urls) ----------
PROMPT_WRAP = "{q}"  # sent exactly as a customer would type it


def ask_claude(q):
    client = anthropic.Anthropic(api_key=KEYS["ANTHROPIC_API_KEY"])
    tools = [{"type": "web_search_20250305", "name": "web_search"}]  # basic search: inline citations like the claude.ai app
    messages = [{"role": "user", "content": PROMPT_WRAP.format(q=q)}]
    for _ in range(5):  # resume if the server-side search loop pauses
        resp = client.beta.messages.create(
            model=MODELS["claude"], max_tokens=16000, tools=tools, messages=messages,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        if resp.stop_reason != "pause_turn":
            break
        messages = messages[:1] + [{"role": "assistant", "content": resp.content}]
    text, urls = [], []
    for b in resp.content:
        if b.type == "text":
            text.append(b.text)
            for c in (b.citations or []):
                if getattr(c, "url", None):
                    urls.append(c.url)
    return "".join(text), urls


def ask_chatgpt(q):
    client = OpenAI(api_key=KEYS["OPENAI_API_KEY"])
    resp = client.responses.create(model=MODELS["chatgpt"], tools=[{"type": "web_search"}],
                                   input=PROMPT_WRAP.format(q=q))
    urls = []
    for item in resp.output:
        for part in getattr(item, "content", None) or []:
            for a in getattr(part, "annotations", None) or []:
                if a.type == "url_citation":
                    urls.append(a.url)
    return resp.output_text, urls


def ask_gemini(q):
    client = genai.Client(api_key=KEYS["GEMINI_API_KEY"])
    resp = client.models.generate_content(
        model=MODELS["gemini"], contents=PROMPT_WRAP.format(q=q),
        config=gtypes.GenerateContentConfig(tools=[gtypes.Tool(google_search=gtypes.GoogleSearch())]))
    urls = []
    gm = resp.candidates[0].grounding_metadata if resp.candidates else None
    for ch in (gm.grounding_chunks or []) if gm else []:
        if ch.web:
            # Gemini hides real URLs behind redirect links; the title/domain holds the site name.
            urls.append(ch.web.domain or ch.web.title or ch.web.uri)
    return resp.text or "", urls


def ask_perplexity(q):
    # Perplexity's Agent API (replaced Sonar chat completions in 2026)
    req = urllib.request.Request(
        "https://api.perplexity.ai/v1/agent", method="POST",
        data=json.dumps({"preset": MODELS["perplexity"], "input": PROMPT_WRAP.format(q=q)}).encode(),
        headers={"Authorization": f"Bearer {KEYS['PERPLEXITY_API_KEY']}", "Content-Type": "application/json",
                 "User-Agent": "aeo-tracker/1.0"})
    with urllib.request.urlopen(req) as r:
        d = json.load(r)
    text, urls = [], []
    for item in d.get("output", []):
        if item.get("type") == "search_results":
            urls += [s["url"] for s in item.get("results", []) if s.get("url")]
        for part in item.get("content") or []:
            if part.get("type") == "output_text":
                text.append(part["text"])
    return "".join(text), urls


ASK = {"claude": ask_claude, "chatgpt": ask_chatgpt, "gemini": ask_gemini, "perplexity": ask_perplexity}


# ---------- Competitor extraction ----------
def competitors(answer):
    """Use Claude to pull every brand or shop named in an answer (minus yours)."""
    if not answer.strip():
        return []
    client = anthropic.Anthropic(api_key=KEYS["ANTHROPIC_API_KEY"])
    resp = client.messages.create(
        model=MODELS["claude"], max_tokens=2000, output_config={
            "effort": "low",
            "format": {"type": "json_schema", "schema": {
                "type": "object", "additionalProperties": False, "required": ["brands"],
                "properties": {"brands": {"type": "array", "items": {"type": "string"}}}}}},
        messages=[{"role": "user", "content":
                   f"List every business, brand, maker, shop or marketplace named in this AI answer as a place "
                   f"to buy or a maker of {CONFIG['category']}. Exclude {CONFIG['brand']}. "
                   "Names only, no duplicates.\n\n<answer>\n" + answer + "\n</answer>"}])
    text = next((b.text for b in resp.content if b.type == "text"), '{"brands": []}')
    return json.loads(text)["brands"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default="claude,chatgpt,gemini,perplexity")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    engines = [e for e in args.engines.split(",") if e]
    missing = [e for e in engines if not has_key(e)]
    engines = [e for e in engines if e not in missing]
    if missing:
        print("Skipping (no key yet):", ", ".join(missing))
    if not has_key("claude"):
        sys.exit("Need ANTHROPIC_API_KEY in .env (it also powers competitor extraction).")

    prompts = get_prompts()[: args.limit or None]
    today = datetime.date.today().isoformat()
    outdir = HERE / "runs" / today
    outdir.mkdir(parents=True, exist_ok=True)
    summary = []

    for engine in engines:
        raw = []
        for q in prompts:
            try:
                answer, urls = ASK[engine](q)
            except Exception as e:  # keep going; one bad call shouldn't sink the run
                print(f"  ! {engine} failed on '{q}': {e}")
                continue
            comps = competitors(answer)
            cited = [u for u in urls if DOMAIN in (u or "")]
            mentioned = bool(BRAND.search(answer)) or bool(cited)
            print(f"  {ENGINE_LABEL[engine]:<10} {'MENTION' if mentioned else '-':<8} {'CITED' if cited else '-':<6} {q}")
            raw.append({"prompt": q, "answer": answer, "urls": urls, "competitors": comps})
            summary.append({"date": today, "engine": ENGINE_LABEL[engine], "prompt": q,
                            "brand_mentioned": mentioned, "cited_with_link": bool(cited),
                            "cited_url": cited[0] if cited else "", "competitors": ", ".join(comps),
                            "sources": " ".join(dict.fromkeys(u for u in urls if u))})
            time.sleep(1)
        (outdir / f"{engine}.json").write_text(json.dumps(raw, indent=1))
        hits = sum(r["brand_mentioned"] for r in summary if r["engine"] == ENGINE_LABEL[engine])
        print(f"{ENGINE_LABEL[engine]}: {len(raw)} prompts, {CONFIG['brand']} mentioned in {hits}")

    if summary:
        with open(outdir / "summary.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(summary[0]))
            w.writeheader()
            w.writerows(summary)
        print(f"Saved {outdir / 'summary.csv'}")


if __name__ == "__main__":
    main()
