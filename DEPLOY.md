# Deploying LedgerMind Swarm

The code is committed locally in this folder (`main`, clean tree). Only the
GitHub side is outstanding, because the assistant's GitHub connection can write
repository contents but is not granted repository creation or Pages settings.

## 1. Create the empty repository (human, 20 seconds)

Open <https://github.com/new?name=ledgermind-swarm&visibility=public>, leave
README / .gitignore / license unchecked, press **Create repository**.

## 2. Push and publish (one command)

```bash
cd work/ledgermind-swarm
./scripts/deploy_github.sh
```

It pushes `main`, pushes a `gh-pages` branch built from `docs/`, tries to enable
Pages through the API, and curls the live URL.

## 3. If the site is still 404

Pushing a `gh-pages` branch normally enables Pages automatically. If it does
not, the Pages setting needs one click:

1. <https://github.com/Hoya1203/ledgermind-swarm/settings/pages>
2. **Source**: Deploy from a branch
3. **Branch**: `gh-pages` / `/ (root)` → Save
4. Wait for the first build (~30 s), then open
   <https://hoya1203.github.io/ledgermind-swarm/>

Check status:

```bash
gh api repos/Hoya1203/ledgermind-swarm/pages --jq '.html_url, .status'
gh api repos/Hoya1203/ledgermind-swarm/pages/builds/latest --jq '.status'
```

## 4. Verify the live site

- The page loads with the dashboard (not a README): the site is served from
  `docs/` (or the `gh-pages` root), not from the repository root.
- Click **Run batch** on `quarter-close`: KPIs, pipeline, event log and decision
  queue fill in; the footer badge reads **parity 3/3**.
- Open **Audit chain → Tamper record #7**: the chain breaks at record 7.
- Open <https://hoya1203.github.io/ledgermind-swarm/assets/data.js> — it should
  download/display JavaScript, which proves the static assets are served.

## 5. After the URL is live

- `devpost_submission.md` → "Try it out" already contains the URL.
- `README.md` already contains the URL.
- `demo.mp4` closing card shows the URL; regenerate if the final URL differs:

```bash
python3 scripts/make_demo_video.py --out demo.mp4 --screens demo_assets
```

Screenshots for the video can be saved as `demo_assets/dashboard.png` (the
dashboard after a run); the video uses it in place of the generated report card.

## Alternative: no deployment at all

`dist/ledgermind-swarm.html` is a single 137 KB file with the CSS and all four
scripts inlined. Double-click it — the dashboard runs from disk, offline, with
no server.
