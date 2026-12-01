# AEO Tracker

More and more people ask ChatGPT or Perplexity where to buy something instead of searching Google. I wanted to know whether a small brand shows up in those answers, and who shows up instead, so I built this.

It asks ChatGPT, Claude, Gemini, and Perplexity the same set of shopper questions, with web search turned on, and records three things for every answer.

- Was the brand mentioned?
- Was the brand's website cited with a link?
- Which competitors were named instead?

Run it every month with the same frozen prompts and you get a simple trend line for AI visibility (answer engine optimization, or AEO).

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then paste your API keys into .env
```

Edit `config.json` with your brand name, website, and category, and put your shopper questions in `prompts.txt`. The example brand is made up.

## Run it

```bash
.venv/bin/python run.py                  # every engine with a key, every prompt
.venv/bin/python run.py --engines claude # one engine
.venv/bin/python run.py --limit 2        # quick, cheap test
```

Results go to `runs/<date>/`, with the raw answers as JSON and a `summary.csv` you can open in any spreadsheet.

## Notes

- Engines without a key are skipped, so you can start with just one. Claude is required because it also pulls the competitor names out of each answer.
- Gemini hides real source URLs behind redirect links, so its citations are recorded by domain.
- Keys stay in `.env`, which is ignored by git.

Built with Claude Code.
