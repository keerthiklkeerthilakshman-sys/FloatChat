# Verification — 10 November 2026

## Map discovery and interface update — 14 November 2026

- **83 automated tests passed** (69 existing + 14 discovery cases); JavaScript syntax check passed. The existing Starlette test-client deprecation warning remains non-failing.
- New checks cover public-index grouping, date/radius filtering, date-line and legacy longitude handling, empty results, HTTP/network/format/size errors, blocked redirects and arbitrary URLs, session-bound choices, inactive preparation, explicit Upload activation, stale selections, replacement, expiry, aggregate memory budgets, and unchanged permanent-database bytes/files.
- Live public catalogue search at **3°N, 90°E, within 250 km, 1–31 March 2024** returned **2 floats and 7 matching profile files**: 2902395 and 2903132. The browser displayed observation dates and matching coverage.
- Selected **2902395** in the browser. FloatChat downloaded the real `2902395_prof.nc`, prepared it in memory, displayed coverage **10 December 2015–21 October 2024**, **334 profiles / 256,786 measurements**, and kept the chat disabled until **Upload**.
- After Upload, a live Groq summary correctly reported one float, 334 profiles and 256,786 measurements from the selected file. Switching to permanent restored **442,938 measurements / 920 profiles / 5 floats** with a separate visible conversation; switching back restored the temporary conversation.
- Real single-file download `D2902395_312.nc` also succeeded (**64,172 bytes, 730 measurement rows**, observation date 30 March 2024). This file declares two sampling profiles; UI wording says “profile file” and uses parsed usable counts rather than promising one profile per file.
- Browser anomaly controls on the downloaded file, temperature spikes at **0–200 dbar**, returned **32,935 assessed / 147 candidates / 2,004 unassessed**. These are screening candidates, not confirmed scientific events. The chart rendered with larger labels and a scrolling legend on mobile.
- Browser-tested map clicking updates latitude/longitude, radius caption and date context. Fixed a marker-click dispatch race found in browser testing; a fresh direct marker click now selects float 2902395, preserves the region coordinates, completes the download and reports no new browser errors. Removing a file clears temporary chat, disables queries in the empty temporary workspace, and does not silently select permanent data.
- Desktop **1440×1050** and mobile **390×844** inspected. Mobile document width was **390 px**, with no page overflow. The corrected final flow reported no browser errors. Manual file input, sidebar and SIH text are absent. The decoration is an original float illustration and subtle wave SVGs, with no animals and reduced-motion support.
- Screenshots: `output/playwright/new-home-desktop.png`, `new-home-mobile.png`, `discovery-ready-desktop.png`, `discovery-mobile.png`, and `new-anomaly-mobile.png`.
- Discovery requires the public Argo services. The permanent starter collection was not expanded. This remains a local, single-process application with bounded in-memory sessions.

## Anomaly detection update — 14 November 2026

- **69 automated tests passed**, including all 42 original tests. JavaScript syntax checks passed. The existing Starlette test-client deprecation warning remains non-failing.
- New tests cover known temperature/salinity outliers, constant/zero-MAD baselines, one contribution per profile-pressure bin, distinct float/month/location/pressure/mode cohorts, missing data, sparse groups, unequal pressure spacing, isolated spikes, smooth linear and curved monotonic profiles, large gaps, strict options validation, scan limits, result caps, source isolation, upload removal and byte-identical permanent data.
- On the real permanent collection, the default peer check assessed **328 temperature profile-pressure bins**, flagged **7**, and left **33,549** unassessed. The salinity peer check reported **insufficient comparable data**, rather than calling the collection anomaly-free.
- The final spike method assessed **435,918 temperature measurements**, flagging **659** candidates; it assessed **323,427 salinity measurements**, flagging **1,234**. These are exploratory screening outputs, not confirmed errors or validated scientific events. No ground-truth detection accuracy is claimed.
- Tested a live Groq request using the existing local configuration: a custom request for temperature spikes on float 2902395 between 0 and 200 dbar correctly routed to the local detector with those exact options. No API key was printed or copied into source. This verifies routing for that request, not arbitrary model interpretation.
- Browser checks exercised the anomaly controls, comparison chart, flagged-location map and CSV export. Output explicitly separates assessed, flagged and unassessed counts and shows the analysis unit and threshold.
- Uploaded the real `2902300_prof.nc` file and ran `Find salinity spikes` from chat: **14,189 assessed, 352 candidates, 1,039 unassessed**, restricted to that temporary file. Checked its chart at 390×844 with no horizontal page overflow. The chart legend scrolls within narrow screens to avoid overlapping axis labels.
- All temporary analysis stays in the selected source; no schema migration, permanent anomaly table, dependency addition or permanent-data update was required.

The remaining sections record the original implementation checks from 10 November. Their original live-Groq verification limit is superseded only by the specific routing check above.

## Automated checks

`python -m pytest -q`: **42 passed**. `node --check web/app.js`: passed.

The test suite exercises real NetCDF3 and NetCDF4 bytes rather than mocking the parser. It checks:

- Raw versus adjusted measurements, missing adjusted values, QC rejection, per-parameter BGC modes, raw oxygen exclusion, time conversion and longitude normalization.
- Invalid files, expanded-size limits, invalid extensions, oversized uploads and atomic replacement.
- Persistent data and two simultaneous upload sessions returning different, known temperatures.
- The permanent database remaining byte-for-byte unchanged after upload, query and removal; no upload file appearing in the test filesystem directory.
- Upload removal, replacement, session expiration, key cleanup and separate source histories.
- Read-only SQL enforcement, hidden-table access rejection, extension/file access rejection, multi-statement rejection, recursive-query rejection, result caps and execution deadlines.
- Groq-compatible request payloads, one SQL correction attempt, actual-result summarization and explicit authentication failure, using a simulated Groq HTTP transport.

The installed Starlette version emits one test-client deprecation warning about its HTTPX integration. All tests pass; the application runtime uses HTTPX directly for Groq requests.

## Real-data and browser checks

- Downloaded and ingested five public GDAC float profile files listed in `data/seed-manifest.json`.
- Verified **442,938 observation rows, 920 profiles, five floats**, from 2015-12-10 to 2025-05-05.
- Re-running ingestion skipped already imported identical files.
- Executed the equatorial March example against the permanent data: **10.781 °C across 9,991 valid measurements**, with the disclosed filters 5°S–5°N, March across all available years, and all pressures. This is an observation-weighted collection result, not global ocean surface temperature.
- Opened the actual application in Microsoft Edge, inspected the rendered map, executed a temperature-by-pressure question, viewed its SQL and exported its CSV.
- Uploaded the real `2902300_prof.nc` file through the browser. The temporary workspace showed **15,301 observations, 152 profiles and one float**. Its summary returned mean temperature **5.312 °C** from **15,022** valid temperature measurements and mean salinity **34.421 PSU** from **15,241** valid salinity measurements.
- Removed that file through the UI and confirmed return to the permanent source.
- Checked desktop rendering at 1440×1000 and mobile rendering at 390×844. The mobile document width equals its viewport width; no horizontal page overflow.
- Browser inspection found and fixed an HTML input-pattern compatibility issue in the settings form. Server restart invalidates old session tokens as expected; the frontend creates a new session on reload.

Screenshots from verification are under `output/playwright/` (ignored by Git).

## Verification boundary

No live Groq API key was supplied. The integration and failure/retry paths were tested using simulated HTTP responses; real-provider model quality, account permissions and rate limits remain to be checked after the user enters a key. Without a key, only clearly labelled example questions are supported.

The application is a local, single-process prototype. Public hosting, distributed sessions and scientific validation of arbitrary model-generated queries are outside this verification.
