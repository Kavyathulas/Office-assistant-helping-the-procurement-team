# Are the 12 buses booked?

"Chief, your office assistant": it reads a company's renewal records, says whether the buses are really held, shows the true price increase and whether it is approved, and names who must act and by when.

It only advises. Nothing is sent, booked or signed. All companies, people and records are fictional exercise data.

## Run it

Python 3.9 or later. No packages to install.

```sh
python app.py
```

Then open http://localhost:8000.

To answer every question for a data folder and check the result:

```sh
python solver.py data/1000/renewal > pilot.jsonl
python check.py renewal 1000 pilot.jsonl
```

In Windows PowerShell 5.1, run the first command as `cmd /c "python solver.py data/1000/renewal > pilot.jsonl"`, because `>` there writes a format the checker cannot read.

## Results

| Data | Groups correct | Score |
| --- | --- | --- |
| 1,000 people | 605 / 605 | 20 / 20 |
| 10,000 people | 6,005 / 6,005 | 20 / 20 |

See [extras/SUBMISSION.md](extras/SUBMISSION.md) for one worked decision, performance figures and limits.

## What is where

| Path | Purpose |
| --- | --- |
| `solver.py` | The rules that produce the answers (no AI, no network) |
| `app.py`, `web/` | Local web page |
| `demo.py` | Explanation in the terminal |
| `ai.py` | Optional AI rewording, off by default |
| `check.py`, `data/` | Organisers' checker and data |
| `extras/` | Submission note and benchmark |

## Optional AI answer

Copy `.env.example` to `.env`, add your own Gemini API key, and tick **AI answer** on the page. A few facts about one answer are sent to Google, and the reply is shown only if it passes local checks. Never commit `.env`.

The code was written with help from Claude Code.
