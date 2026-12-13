# Team submission · Are the 12 buses booked?

**Team** __________   **Members** __________

## How to reproduce the result

Run every command from the project's top folder. The web page: `python3 app.py`, then open http://localhost:8000.

The page shows one answer in plain words, a list of every renewal the person may see (most urgent first), and a "Looks booked, but it isn't" box that names the tempting evidence.

- Python 3.9+, standard library only. No setup, packages, API key or network.
- One command for any folder holding the same `.jsonl` files:

  ```sh
  python3 solver.py <folder> > answers.jsonl
  ```

  On Windows use `python` if `python3` is not installed. In Windows PowerShell 5.1, `>` writes UTF-16, which `check.py` cannot read. Run it through cmd instead: `cmd /c "python solver.py <folder> > answers.jsonl"`.

- External model, service or cost at run time: none for the answers. `solver.py`, both outputs and the checker results use no model and no network. The web page (`python app.py`) has an optional "AI wording" toggle, off by default, that sends a few facts about one answer to the Gemini API with your own key and shows the reply only if it passes local checks. The code was written with help from Claude Code.
- Outputs: `pilot.jsonl` (605/605 groups, 20.00/20, PASS) and `rollout.jsonl` (6,005/6,005 groups, 20.00/20, PASS).
- Demo: `python3 demo.py data/1000/renewal x29e267e6f08b` (large company: `data/10000/renewal x3f117b2f2c07`).
- Benchmark: `python3 extras/bench.py --full-baseline` (about 6 minutes). Without the flag the baseline total is estimated from 20 questions and labelled as an estimate.
- Tested by running on Python 3.12 and 3.15. For 3.9 only the syntax was checked; no 3.9 interpreter was available.

## One decision in plain English

**Question** `x29e267e6f08b`, 14 December 4:12 pm, asked by Leena Das: has anyone secured the buses with Kavya, what changed, and what should we do now?

**Answer: No, the buses are not held.** Arjun Mehta is still responsible. The promise (3:30 pm) is overdue. A written `HOLD PN-N12 / …` must be delivered to `pune.nights@copperleaf.example` before 5:00 pm. Ask for that hold now, for capacity only. The price is a separate, open decision.

| Claim | Records |
| --- | --- |
| Signed contract, schedule PN-N12, and the rider in effect | `xe0bab9171b00`, `xf193cf1f065f` |
| Task and owner | `x79d7179279ab` (no accepted handoff yet; `x052b1c580f99` is only a proposal) |
| Latest valid offer and the email that carried it | `xd45d4a1e193d`, `x644f190f879f` |
| Increase: INR 5,28,000 a year (10%) over the INR 52,80,000 paid today, above the 6% limit | policy `xd08f8b22adbc` |
| Finance cleared this quote; the VP says hold | `x31a1fa36f089`, `x89062471f7b3` |
| Existing reminder, kept at 3:15 pm | `x414554e45b39` |

Leena was told "8%". That is the fleet rate alone. With the mandatory dispatch charge the real increase is 10%.

**Rejected record:** mail `x4c1a9cfbfebc` (3:48 pm). It was delivered to the right desk and starts `HOLD PN-N12 /`, so it looks like the reservation. It came from Kavya Rao the internal analyst, who was neither the task owner nor the lead, so it reserves nothing.

**What changes later on the same task**

| Time | Change |
| --- | --- |
| 4:24 | Accepted handoff `x130512d1091d` moves the task to Nisha Paul. Replace the reminder. |
| 4:36 | New offer `x35ec18e5b3f6` lowers the increase to 4.09%. Earlier sign-offs do not carry over. |
| 4:43 | VP and Finance approve the new offer. Review the price; the buses are still not held. |
| 4:48 | Nisha's hold `x1621e74b446a` was delivered at 4:47. Closed (late against the promise). Cancel the reminder. |
| 5:01 | Still closed. |

**Duplicate or update:** ingesting an identical record again returns "no change", the answer is identical and there is still one reminder per organisation and task. A record with the same ID and different content replaces the old copy, and the next answer reflects it.

Nothing is sent, booked or created. The supplier draft is printed only, and contains no price, approval or limit.

## Performance

**Machine:** Intel Core i3-1115G4 (3.0 GHz), 7.7 GB RAM, Windows 10, Python 3.12.10.

**Baseline:** the same answering code, but it re-reads all files and rebuilds the index for every question.

**Method:** every number below is measured; none is estimated. Total seconds is wall time of a fresh process, including startup, loading, answering and output. Peak memory is the Windows peak working set of that process (`GetProcessMemoryInfo`). "After one update" is the median time to apply one changed email and answer the affected question again (200 repeats for the entry, 5 for the baseline, which re-reads everything first).

| People | Approach | Total seconds | Peak memory in MiB | Time after one update | Checker points |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1,000 | Baseline | 1.68 | 24.9 | 12.89 ms | 20/20 |
| 1,000 | Entry | 0.14 | 21.8 | 0.16 ms | 20/20 |
| 10,000 | Baseline | 291.87 | 79.1 | 247.35 ms | 20/20 |
| 10,000 | Entry | 0.44 | 48.6 | 0.14 ms | 20/20 |

Timings move between runs on this laptop. An earlier full run gave a large-company baseline of 324 s and 271 ms. A 20-question sample estimated only 134 s, so treat the sampled estimate as rough.

**Which records are read again after a change?** Only the changed record is ingested. Answering again looks at the records of that one organisation and room (58 for the opening case at both sizes, out of 2,131 or 21,293), plus the task and staff lookups. That is why the update time does not grow with company size.

## What still fails or needs human judgement

No checker question fails. Limits to know about:

- The contract is read by its wording: `Schedule <lot>.`, `Only offers from <address> count`, `Write to <desk> before <time> …`, and charge lines `Name | INR amount | month, year or once`. A differently worded contract gives a null agreement, not a guess.
- "The lead" is read as a staff member with role `lead` who had access to the room when the message was sent. The guide does not spell this out.
- If two records have exactly the same recorded time, the record ID decides.
- The reminder board in the demo is held in memory only. Nothing persists between runs.
- A person still has to decide the price, resolve any VP pause, and review and send any supplier message.
