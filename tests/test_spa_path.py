"""The frontend catch-all serves files under frontend/ and nothing else.

Code scanning #230 flagged the path check; it was a correct check in a
shape the scanner does not know (Path.resolve + relative_to). It is now
realpath + startswith. These checks call the route: an asset is served, a
traversal in any spelling gets the page shell, never the file.

    python tests/test_spa_path.py
"""
from _harness import app_db, check  # noqa: I001 - first: temp stores

app_db()

from fastapi.testclient import TestClient  # noqa: E402

import src.main as m  # noqa: E402

c = TestClient(m.app)
SHELL = m._INDEX_TEXT[:60]

r = c.get("/js/app.js")
check("an asset under frontend/ is served as itself", r.status_code == 200 and "import" in r.text[:2000]
      and SHELL not in r.text[:200])
r = c.get("/index.html")
check("index.html is the shell with its build stamp", r.status_code == 200 and r.text.startswith(SHELL))
for path in ("../src/main.py", "..%2Fsrc%2Fmain.py", "js/../../src/main.py", "%2e%2e/src/main.py",
             "....//src/main.py", "js/..%5C..%5Csrc%5Cmain.py"):
    r = c.get("/" + path)
    check(f"a traversal ({path}) gets the page shell, not the file",
          r.status_code in (200, 404) and "FastAPI" not in r.text and "import asyncio" not in r.text)
r = c.get("/no/such/page")
check("an unknown page is the SPA shell", r.status_code == 200 and r.text.startswith(SHELL))
r = c.get("/api/nope")
check("an unknown API path is a 404, not the shell", r.status_code == 404)

check.done()
