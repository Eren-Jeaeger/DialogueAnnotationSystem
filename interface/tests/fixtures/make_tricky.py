"""Regenerates tricky.csv byte-exactly in exportHandoff format (DictWriter, utf-8, CRLF rows)."""
import csv
from pathlib import Path

COLS = ["item_id", "language", "knowledge", "history", "reply"]
ROWS = [
    ("TR-0001", "Paris, the capital, is large", "Hi, how are you?\nFine, thanks.\nTell me, please", "It is big, yes."),
    ("TR-0002", 'He said "hello" and then "bye".', "Did he?\nYes.\nReally?", 'Yes: "really".'),
    ("TR-0003", "line one\nline two\n\nline four", "Any news?", "Nothing at all."),
    ("TR-0004", "Plain fact.", "Hello\nHi there\nWhat now?", "Long reply. " * 50),
    ("TR-0005", "One turn only.", "Just one question?", "Just one answer."),
    ("TR-0006", "No history here.", "", "Reply without history."),
    ("TR-0007", "لاہور پاکستان کا ایک بڑا شہر ہے۔", "یہ کہاں ہے؟\nپاکستان میں۔\nکتنا بڑا؟", "بہت بڑا۔"),
    ("TR-0008", "Great \U0001F600 job \U0001F389 family \U0001F468\u200d\U0001F469\u200d\U0001F467", "Nice\nThanks \U0001F600", "Party \U0001F389"),
    ("TR-0009", "cafe\u0301 a\u0308 n\u0303 z\u0301\u0302\u0303", "Combining?\nYes.\nShow me", "o\u0308 u\u0308"),
    ("TR-0010", "  =SUM(A1)  ", "  leading and trailing  \nok\n  q  ", "=SUM(A1)  "),
]

if __name__ == "__main__":
    with open(Path(__file__).with_name("tricky.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for i, k, h, r in ROWS:
            w.writerow({"item_id": i, "language": "en", "knowledge": k, "history": h, "reply": r})
