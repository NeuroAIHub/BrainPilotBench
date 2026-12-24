"""Keep tool feedback short and aggregate. Detailed diagnostics remain in the lab."""

import re

bad = re.compile(
    r"(?i)(?:/[a-zA-Z0-9_.-]+/|\.env\b|api[-_ ]?key|bearer\s|authorization|private key|sk-[\w-]{8,}|base64|[A-Za-z0-9+/=_-]{75,}|(?:https?|file)://|participant[_ -]?(?:id|#|\d)|subject[_ -]?(?:id|#|\d)|(?:sample|stimulus|voxel|record|row|response|target|example|sentence)[_ -]?(?:id|#|\d|\[)|\b(?:layers|states|groups|targets|y|x|voxels|responses)\s*\[|\barray\s*\(|\[\s*\[)"
)
number = re.compile(r"(?<![a-zA-Z])[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?")
allowed = re.compile(
    r"(?i)(?:score|method|name|shape|dtype|dim|layer|block|node|model|regist|baseline|reference|candidate|corr|pearson|rsa|ridge|mean|average|median|std|norm|min|max|range|pool|gain|delta|diff|ratio|power|scale|width|rank|best|test|valid|train|penalty|alpha|beta|kernel|count|groups|size|elapsed|time|singular|eigen|coggan|bracci|V2|V4|IT|Pereira|feature|spars|finite|error|total|accura|proxy|fusion|blend|concat|mix|weighted|pca|bias|pooled|combined|similarity|sigma|combo|top|check|embed|effec|ok|passed|done|saved|submitted|success|warning)"
)


def aggregate(out, rc):
    if not out.strip():
        return "(no output)"
    if rc:
        found = re.findall(
            r"(?m)^([A-Za-z]\w*(?:Error|Exception)|KeyboardInterrupt|SystemExit)(?::|$)", out
        )
        lines = re.findall(r'File "development.py", line (\d+)', out)
        what = found[-1] if found else "Python stopped with status " + str(rc)
        if lines:
            what += " at program line " + lines[-1]
        if found and found[-1] in [
            "NameError",
            "ModuleNotFoundError",
            "AttributeError",
            "UnboundLocalError",
            "TypeError",
            "SyntaxError",
            "IndentationError",
            "IndexError",
            "ValueError",
        ]:
            why = out.splitlines()[-1].strip()
            if (
                why.startswith(found[-1])
                and len(why) < 180
                and not bad.search(why)
                and len(number.findall(why)) <= 4
            ):
                what += " " + why[len(found[-1]) :]
        return what + "."
    kept = []
    removed = False
    floats = 0
    for row in out.splitlines():
        x = row.strip()
        if not x:
            continue
        ns = number.findall(x)
        fl = sum(1 for n in ns if any(t in n for t in (".", "E", "e")))
        if (
            len(x) > 320
            or not x.isascii()
            or not x.isprintable()
            or bad.search(x)
            or len(ns) > 16
            or fl > 5
            or floats + fl > 96
            or re.search(r"(?:\d\.\d+(?:e[-+]?\d+)?[,\s]+){3}", x, re.I)
            or not (
                allowed.search(x)
                or re.fullmatch(r"(?:\(\d+(?:,\s*\d+){0,4},?\)\s*){1,3}", x)
                or re.fullmatch(r"(True|False|None|OK|Done|Saved)", x)
            )
            or len(kept) >= 60
        ):
            removed = True
            continue
        kept.append(x)
        floats += fl
    if removed:
        kept.append(
            "Some output was withheld. Print only labeled aggregate scores, comparisons or shapes, in short lines with at most 5 decimal values each."
        )
    return "\n".join(kept) or "(no output)"
