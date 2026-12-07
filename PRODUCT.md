# Paper Podcast - 科研播客

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

- **Primary users**: Animal genomics, quantitative genetics, and bioinformatics researchers (primarily the author himself, plus domain peers sharing similar research interests).
- **Situation & job**: Listening to weekly Chinese dual-host audio summaries during commutes or breaks for rapid literature screening, then using the web companion to scan bilingual article catalogs, open or copy DOI links into Zotero for deep reading, check full transcripts, or subscribe in podcast apps.

## Product Purpose

Deliver a reliable, friction-free companion web player and bilingual literature index at `https://podcast.guoyingwei.top/` so domain researchers can quickly listen to each weekly research briefing, scan which papers were covered with their true publication/online dates and journals, and jump directly to original DOIs or transcripts.

## Positioning

Unlike generic entertainment podcast landing pages or AI hype showcases, Paper Podcast is a focused research utility bridging upstream daily personalized triage (`guoyingwei6/ZotWatch2`) and downstream listening/publishing channels (web player, Xiaoyuzhou RSS feed, and WeChat Official Account podcast drafts).

## Operating Context

- Automated GitHub Actions runs every Monday at `07:00` Beijing time (`23:00` UTC Sunday): selects top unplayed candidates from the past 7 days of `ZotWatch2`, fetches abstracts/open full text and Crossref metadata, generates dual-host Chinese dialogue and highlights, synthesizes Edge TTS audio, uploads MP3 + transcripts to GitHub Releases, updates `feed.xml`, and deploys static assets to GitHub Pages (`https://podcast.guoyingwei.top/`).
- Local companion workflow uploads weekly MP3s and bilingual shownotes into the WeChat Official Account podcast draft box.

## Capabilities and Constraints

- **Static single-file architecture**: Plain static HTML/CSS/JS in a single `index.html` with zero frontend build tooling, deployed directly via GitHub Pages.
- **Client-side feed parsing**: Fetches and parses same-origin `feed.xml` directly in the browser, rendering episode metadata, audio playback controls, speed switching, collapsible bilingual article lists, search/filtering across archive episodes, and transcript links (`script-YYYY-MM-DD.txt` from GitHub Releases).
- **Dual theme**: Supports persistent light and dark reading/listening modes.
- **Preserved assets**: Relies on existing `cover.jpg`, `feed.xml`, `CNAME`, and GitHub Releases MP3/script URLs.
- **Metadata integrity**: Single-paper dates must reflect true publisher publication or online/posted dates (omitted when unavailable; never substituted with crawler/feed-fetch dates).

## Brand Commitments

- **Name**: `Paper Podcast - 科研播客`
- **Host framing**: Dual PhD hosts — 小薇 (female, experimental/research design focus) and 老张 (male, bioinformatics/methodology focus).
- **Voice & tone**: Plain, restrained academic utility copy; no hype, fabricated metrics, or promotional fluff.
- **Visual identity anchor**: Fixed square podcast cover `cover.jpg` and existing dual-theme static web experience.

## Evidence on Hand

- Live production `feed.xml` containing historical and weekly episodes (33 episodes, 645+ literature items as of `2026-12-07`), live audio/transcript release assets on `guoyingwei6/paper-podcast`, live Xiaoyuzhou RSS feed consumption (`https://podcast.guoyingwei.top/feed.xml`), and fixed cover art `cover.jpg`.
- No fabricated listener counts, testimonials, ratings, or benchmarks may be added.

## Product Principles

1. **Listening and literature lookup first**: Play controls, episode overview, and scannable bilingual paper lists with clickable DOIs sit ahead of chrome or decoration.
2. **Metadata honesty**: Never display proxy fetch timestamps or uncertain metadata as scholarly facts; omit missing fields cleanly.
3. **Calm academic scanability**: Bilingual titles, journal names, and publication dates must scan cleanly on both desktop and mobile viewports without cramped wrapping or visual noise.
4. **Zero-build resilience**: Single-file static execution against `feed.xml` must tolerate historical item format variations gracefully without third-party runtime complexity.
