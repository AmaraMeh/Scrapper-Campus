# Univdocs Drive Downloader

Full guide to download exams from Univdocs and optionally upload to Google Drive.

## Requirements

- Python 3.10+
- Internet connection
- Packages:
  - requests
  - beautifulsoup4
  - lxml
  - tqdm
  - gdown
  - pydrive2

Install:

```
pip install requests beautifulsoup4 lxml tqdm gdown pydrive2
```

## Files

- univdocs_drive_downloader.py: main script
- client_secrets.json: Google OAuth client secrets (optional, only for upload)
- credentials.json: generated after first Google auth
- progress.json: auto-created to resume downloads/uploads

## Basic CLI usage

```
python univdocs_drive_downloader.py
```

You will see:

- 1: Download only
- 2: Download + Upload to Google Drive

## GUI usage

```
python univdocs_drive_downloader.py --gui
```

GUI features:

- Specialty selection (pick one or more, or leave empty to run all)
- Thread count control (1 to 16)
- Delay control between downloads (0.0 to 3.0 seconds)
- Progress bars:
  - Specialty
  - Module
  - Exams
  - Upload
- Live speed counters:
  - Speed (overall)
  - Speed (module)
- Live log output
- Stop button

## Resume behavior

Progress is stored in progress.json:

- downloaded: files already downloaded
- uploaded: files already uploaded

The script skips files already recorded and present locally. You can delete progress.json if you want a clean run.

## Google Drive upload setup

1) Put your OAuth file in the same folder and rename it to:

```
client_secrets.json
```

2) Run the script and choose option 2 (or GUI Download + Upload).

3) A browser window opens to approve Google Drive access.

The script will create and use:

- credentials.json (saved token)
- Root folder: E-Campus Exams

## Speed tuning tips

- RDP itself does not speed up downloads, but a faster RDP network can.
- Try these values:
  - Threads: 8 to 12
  - Delay: 0.0 to 0.5 seconds
- Too many threads can cause more Drive throttling or errors.

## Common warnings

### gdown: Cannot retrieve public link
Some Drive files are not shared publicly. If you own the file, set it to:

- Anyone with the link

Otherwise the script cannot download it.

### Connection timeouts
The script retries several times with backoff. If you see many timeouts:

- Lower threads
- Increase delay
- Try later or use a faster connection

## FAQ

Q: Will RDP make it faster?

A: RDP itself does not. The speed depends on the RDP server's network quality and distance to Google servers.

Q: Can I stop and resume later?

A: Yes. progress.json preserves downloaded and uploaded files.

Q: Can I reset everything?

A: Delete progress.json and your local E-Campus Exams folder if you want a clean re-download.

## Notes

- The script only downloads exam files (filters out TD/cours/exercices).
- Some Google Drive links are blocked or rate-limited; retries are automatic.
