# Univdocs Drive Link Collector

Full guide to collect Google Drive links for exams from Univdocs (no file downloads).

## Requirements

- Python 3.10+
- Internet connection
- Packages:
  - requests
  - beautifulsoup4
  - lxml
  - tqdm

Install:

```
pip install requests beautifulsoup4 lxml tqdm
```

## Files

- univdocs_drive_downloader.py: main script
- progress.json: auto-created to resume link collection
- drive_links.json: output file with a JSON array of objects

## Basic CLI usage

```
python univdocs_drive_downloader.py
```

This writes links to drive_links.json.
Each item includes: specialty, module, title, source, link.

## GUI usage

```
python univdocs_drive_downloader.py --gui
```

GUI features:

- Specialty selection (pick one or more, or leave empty to run all)
- Thread count control (1 to 16)
- Delay control between requests (0.0 to 3.0 seconds)
- Progress bars:
  - Specialty
  - Module
  - Exams
- Live speed counters:
  - Speed (overall)
  - Speed (module)
- Live log output
- Stop button

## Resume behavior

Progress is stored in progress.json:

- links: already saved links

The script skips links already recorded. You can delete progress.json if you want a clean run.

## Speed tuning tips

- RDP itself does not speed up scraping, but a faster RDP network can.
- Try these values:
  - Threads: 8 to 12
  - Delay: 0.0 to 0.5 seconds
- Too many threads can cause more timeouts or errors.

## FAQ

Q: Will RDP make it faster?

A: RDP itself does not. The speed depends on the RDP server's network quality and distance to Google servers.

Q: Can I stop and resume later?

A: Yes. progress.json preserves collected links.

Q: Can I reset everything?

A: Delete progress.json and drive_links.json if you want a clean run.

## Notes

- The script only collects exam links (filters out TD/cours/exercices).
- Some exam pages might not contain a Drive link; those are logged as warnings.
