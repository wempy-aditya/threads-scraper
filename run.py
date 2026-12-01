
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

if __name__ == "__main__":
    import uvicorn
    from app.main import app
    port = int(os.environ.get("PORT", "8085"))
    uvicorn.run(app, host="0.0.0.0", port=port)

