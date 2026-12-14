# Verification harnesses

These jsdom scripts mount the real components against the running backend on port 8000.

Start the backend and dev server first:

```bash
cd ../backend && venv/bin/uvicorn main:app --port 8000
cd ../frontend && npm run dev
```

Then:

```bash
npm run test:auth        # register, validate, edit profile, sign out
npm run test:gate        # signed out vs signed in
npm run test:google-ui   # Google button visibility
npm run test:home        # landing page
npm run test:canvas      # per-account canvas storage
npm run test:analytics   # analytics drift gate; builds a lab and takes minutes
```

The Google token signature is checked server-side:

```bash
cd ../backend && venv/bin/python /tmp/opencode/google_verify.py
```
