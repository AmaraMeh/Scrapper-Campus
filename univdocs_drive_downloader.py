import os
import re
import time
import json
import shutil
import logging
import sys
import threading
import queue
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Any
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm
import gdown

from pydrive2.auth import GoogleAuth
from pydrive2.drive import GoogleDrive

import tkinter as tk
from tkinter import ttk


BASE_URL = "https://www.univdocs.com"
ROOT_FOLDER_NAME = "E-Campus Exams"

SPECIALTIES = {
    "Science et Technologie": "https://www.univdocs.com/p/science-et-technologie.html",
    "Informatique": "https://www.univdocs.com/p/informatique.html",
    "Sciences de la Matiere": "https://www.univdocs.com/p/sciences-de-la-matiere.html",
    "Genie des procedes": "https://www.univdocs.com/p/genie-des-procedes.html",
    "Genie mecanique": "https://www.univdocs.com/p/genie-mecanique.html",
    "Hydraulique": "https://www.univdocs.com/p/hydraulique.html",
    "Electronique": "https://www.univdocs.com/p/electronique.html",
    "Automatique": "https://www.univdocs.com/p/automatique.html",
    "Telecommunications": "https://www.univdocs.com/p/telecommunication.html",
    "Electrotechnique": "https://www.univdocs.com/p/electrotechnique.html",
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)

HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

DOWNLOAD_DELAY = 1.2
REQUEST_TIMEOUT = 30
DOWNLOAD_RETRIES = 3
RETRY_BACKOFF_SECONDS = 5

PROGRESS_FILE = "progress.json"


def load_progress() -> dict:
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"downloaded": [], "uploaded": []}


def save_progress(progress: dict) -> None:
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(progress, f, indent=2)


def sanitize_name(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name[:180] if name else "Sans nom"


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def get_soup(url: str) -> BeautifulSoup:
    r = SESSION.get(url, timeout=REQUEST_TIMEOUT)
    r.raise_for_status()
    return BeautifulSoup(r.text, "lxml")


def normalize_link(href: str) -> str:
    if not href:
        return ""
    if href.startswith("http://") or href.startswith("https://"):
        return href
    return urljoin(BASE_URL, href)


def is_probably_module_link(href: str) -> bool:
    if not href:
        return False
    href = href.lower()
    return (
        "/20" in href
        or "/p/" in href
        or href.endswith(".html")
    )


def extract_module_links(specialty_url: str) -> list[tuple[str, str]]:
    soup = get_soup(specialty_url)
    module_links = []

    for a in soup.select("a[href]"):
        title = a.get_text(" ", strip=True)
        href = normalize_link(a.get("href", "").strip())

        if not title or not href:
            continue

        if "comments" in href.lower():
            continue

        if not is_probably_module_link(href):
            continue

        if title.lower() in {"contactez-nous et confidentialité", "support us"}:
            continue

        module_links.append((sanitize_name(title), href))

    unique = []
    seen = set()
    for title, href in module_links:
        key = (title.lower(), href)
        if key not in seen:
            seen.add(key)
            unique.append((title, href))

    return unique


def extract_exam_links(module_url: str) -> list[tuple[str, str]]:
    """
    Extrait uniquement les liens sous la section 'Examens' d'une page module.
    """
    soup = get_soup(module_url)
    page_text = soup.get_text("\n", strip=True).lower()

    if "examen" not in page_text:
        return []

    exam_links = []

    # Méthode 1: tous les liens contenant 'examen'
    for a in soup.select("a[href]"):
        title = a.get_text(" ", strip=True)
        href = normalize_link(a.get("href", "").strip())

        if not title or not href:
            continue

        title_l = title.lower()

        # On ne veut que les examens
        if "examen" not in title_l:
            continue

        # On ignore les cours / td / exercices
        if any(x in title_l for x in ["cours", "td", "travaux dirig", "exercice"]):
            continue

        exam_links.append((sanitize_name(title), href))

    # Déduplication
    unique = []
    seen = set()
    for title, href in exam_links:
        key = (title.lower(), href)
        if key not in seen:
            seen.add(key)
            unique.append((title, href))

    return unique


def extract_drive_file_id_from_univdocs_page(page_url: str) -> str | None:
    """
    Les liens univdocs sont souvent du type:
    https://www.univdocs.com/p/page.html?<FILE_ID>
    """
    parsed = urlparse(page_url)
    if parsed.netloc.endswith("univdocs.com") and parsed.path == "/p/page.html":
        query = parsed.query.strip()
        if query and re.fullmatch(r"[A-Za-z0-9_\-]+", query):
            return query
    return None


def extract_drive_id_from_drive_url(url: str) -> str | None:
    patterns = [
        r"/file/d/([A-Za-z0-9_-]+)",
        r"id=([A-Za-z0-9_-]+)",
        r"/folders/([A-Za-z0-9_-]+)",
    ]
    for pattern in patterns:
        m = re.search(pattern, url)
        if m:
            return m.group(1)
    return None


def safe_file_exists(path: Path) -> bool:
    return path.exists() and path.is_file() and path.stat().st_size > 0


def _with_retries(action, label: str) -> bool:
    for attempt in range(1, DOWNLOAD_RETRIES + 1):
        try:
            return action()
        except Exception as e:
            if attempt >= DOWNLOAD_RETRIES:
                logging.warning("%s (tentative %s/%s): %s", label, attempt, DOWNLOAD_RETRIES, e)
                return False
            logging.warning("%s (tentative %s/%s): %s", label, attempt, DOWNLOAD_RETRIES, e)
            time.sleep(RETRY_BACKOFF_SECONDS * attempt)
    return False


def download_from_gdrive_file(file_id: str, output_path: Path) -> bool:
    def _do() -> bool:
        url = f"https://drive.google.com/uc?id={file_id}"
        downloaded = gdown.download(url, str(output_path), quiet=True, fuzzy=True)
        return downloaded is not None and safe_file_exists(output_path)

    ok = _with_retries(_do, f"Echec téléchargement fichier Drive {file_id}")
    return ok


def download_from_gdrive_folder(folder_id: str, output_dir: Path) -> bool:
    def _do() -> bool:
        url = f"https://drive.google.com/drive/folders/{folder_id}"
        gdown.download_folder(url=url, output=str(output_dir), quiet=True, use_cookies=False)
        return True

    ok = _with_retries(_do, f"Echec téléchargement dossier Drive {folder_id}")
    return ok


def guess_extension_from_name(name: str) -> str:
    lower = name.lower()
    if lower.endswith(".pdf"):
        return ".pdf"
    if lower.endswith(".docx"):
        return ".docx"
    if lower.endswith(".doc"):
        return ".doc"
    if lower.endswith(".zip"):
        return ".zip"
    return ".pdf"


def _safe_rel_path(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def download_exam(
    title: str,
    href: str,
    target_dir: Path,
    progress: dict,
    local_root: Path,
    download_delay: float,
    stop_event: threading.Event | None = None,
) -> list[Path]:
    """
    Retourne la liste des fichiers réellement téléchargés.
    """
    if stop_event and stop_event.is_set():
        return []

    ensure_dir(target_dir)
    downloaded_files = []

    # Cas 1: lien univdocs /p/page.html?FILE_ID
    univdocs_file_id = extract_drive_file_id_from_univdocs_page(href)
    if univdocs_file_id:
        ext = guess_extension_from_name(title)
        output_path = target_dir / f"{sanitize_name(title)}{ext}"
        rel_path = _safe_rel_path(output_path, local_root)
        if rel_path in progress["downloaded"] and safe_file_exists(output_path):
            return [output_path]
        if safe_file_exists(output_path):
            return [output_path]

        ok = download_from_gdrive_file(univdocs_file_id, output_path)
        if ok:
            progress["downloaded"].append(rel_path)
            save_progress(progress)
            downloaded_files.append(output_path)
            time.sleep(download_delay)
            return downloaded_files

    # Cas 2: lien Google Drive direct fichier
    if "drive.google.com" in href and "/folders/" not in href:
        drive_id = extract_drive_id_from_drive_url(href)
        if drive_id:
            ext = guess_extension_from_name(title)
            output_path = target_dir / f"{sanitize_name(title)}{ext}"
            rel_path = _safe_rel_path(output_path, local_root)
            if rel_path in progress["downloaded"] and safe_file_exists(output_path):
                return [output_path]
            if safe_file_exists(output_path):
                return [output_path]

            ok = download_from_gdrive_file(drive_id, output_path)
            if ok:
                progress["downloaded"].append(rel_path)
                save_progress(progress)
                downloaded_files.append(output_path)
                time.sleep(download_delay)
                return downloaded_files

    # Cas 3: lien Google Drive dossier
    if "drive.google.com" in href and "/folders/" in href:
        folder_id = extract_drive_id_from_drive_url(href)
        if folder_id:
            folder_temp = target_dir / sanitize_name(title)
            ensure_dir(folder_temp)

            before = {p.resolve() for p in folder_temp.rglob("*") if p.is_file()}
            ok = download_from_gdrive_folder(folder_id, folder_temp)
            after = {p.resolve() for p in folder_temp.rglob("*") if p.is_file()}

            if ok:
                new_files = [Path(p) for p in sorted(after - before)]
                downloaded_files.extend(new_files)
                for p in new_files:
                    rel_path = _safe_rel_path(p, local_root)
                    if rel_path not in progress["downloaded"]:
                        progress["downloaded"].append(rel_path)
                if new_files:
                    save_progress(progress)
                time.sleep(download_delay)
                return downloaded_files

    # Cas 4: tentative brute via requests
    def _bruteforce() -> bool:
        response = SESSION.get(href, timeout=REQUEST_TIMEOUT * 2, stream=True)
        content_type = response.headers.get("Content-Type", "").lower()
        if response.ok and (
            "pdf" in content_type
            or "application/octet-stream" in content_type
            or "zip" in content_type
        ):
            ext = ".pdf" if "pdf" in content_type else ".bin"
            output_path = target_dir / f"{sanitize_name(title)}{ext}"
            with open(output_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
            if safe_file_exists(output_path):
                rel_path = _safe_rel_path(output_path, local_root)
                if rel_path not in progress["downloaded"]:
                    progress["downloaded"].append(rel_path)
                    save_progress(progress)
                downloaded_files.append(output_path)
                time.sleep(download_delay)
                return True
        return False

    ok = _with_retries(_bruteforce, f"Tentative requests brute échouée pour {href}")
    if ok:
        return downloaded_files

    return downloaded_files


def download_all_exams(
    local_root: Path,
    progress: dict,
    stop_event: threading.Event | None = None,
    max_workers: int = 5,
    selected_specialties: list[str] | None = None,
    progress_cb: Callable[[str, dict], Any] | None = None,
    download_delay: float = DOWNLOAD_DELAY,
) -> dict:
    summary = {}
    specialties = [
        (name, url)
        for name, url in SPECIALTIES.items()
        if not selected_specialties or name in selected_specialties
    ]
    total_specialties = len(specialties)

    for s_index, (specialty_name, specialty_url) in enumerate(specialties, start=1):
        logging.info("=== Specialite: %s ===", specialty_name)
        if progress_cb:
            progress_cb("specialty_start", {
                "name": specialty_name,
                "index": s_index,
                "total": total_specialties,
            })
        specialty_dir = local_root / sanitize_name(specialty_name)
        ensure_dir(specialty_dir)

        try:
            module_links = extract_module_links(specialty_url)
        except Exception as e:
            logging.error("Impossible de lire la specialite %s: %s", specialty_name, e)
            continue

        summary[specialty_name] = {}

        module_total = len(module_links)
        if progress_cb:
            progress_cb("module_total", {"total": module_total})

        for m_index, (module_name, module_url) in enumerate(
            tqdm(module_links, desc=f"Modules - {specialty_name}"), start=1
        ):
            if stop_event and stop_event.is_set():
                break
            if progress_cb:
                progress_cb("module_start", {
                    "name": module_name,
                    "index": m_index,
                    "total": module_total,
                })
            try:
                exam_links = extract_exam_links(module_url)
            except Exception as e:
                logging.warning("Erreur module %s: %s", module_name, e)
                continue

            if not exam_links:
                continue

            if progress_cb:
                progress_cb("exam_total", {"total": len(exam_links)})

            module_dir = specialty_dir / sanitize_name(module_name)
            ensure_dir(module_dir)

            downloaded_count = 0

            def _task(exam_title: str, exam_href: str) -> int:
                if stop_event and stop_event.is_set():
                    return 0
                try:
                    files = download_exam(
                        exam_title,
                        exam_href,
                        module_dir,
                        progress,
                        local_root,
                        download_delay,
                        stop_event,
                    )
                    if progress_cb and files:
                        progress_cb("files_downloaded", {"count": len(files)})
                    return len(files)
                except Exception as e:
                    logging.warning(
                        "Erreur téléchargement exam '%s' (%s): %s",
                        exam_title, exam_href, e,
                    )
                    return 0

            exam_done = 0
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(_task, t, h) for t, h in exam_links]
                for f in as_completed(futures):
                    if stop_event and stop_event.is_set():
                        break
                    downloaded_count += f.result()
                    exam_done += 1
                    if progress_cb:
                        progress_cb("exam_progress", {
                            "done": exam_done,
                            "total": len(exam_links),
                        })

            if downloaded_count > 0:
                summary[specialty_name][module_name] = downloaded_count

        if progress_cb:
            progress_cb("specialty_done", {
                "name": specialty_name,
                "index": s_index,
                "total": total_specialties,
            })

    return summary


# ---------------- GOOGLE DRIVE ---------------- #

def google_auth() -> GoogleDrive:
    gauth = GoogleAuth()

    if os.path.exists("client_secrets.json"):
        gauth.LoadClientConfigFile("client_secrets.json")
    else:
        raise FileNotFoundError(
            "client_secrets.json introuvable. Mets ton fichier OAuth Google dans le meme dossier."
        )

    if os.path.exists("credentials.json"):
        gauth.LoadCredentialsFile("credentials.json")

    if gauth.credentials is None:
        gauth.LocalWebserverAuth()
    elif gauth.access_token_expired:
        gauth.Refresh()
    else:
        gauth.Authorize()

    gauth.SaveCredentialsFile("credentials.json")
    return GoogleDrive(gauth)


def find_folder_in_parent(drive: GoogleDrive, folder_name: str, parent_id: str | None) -> str | None:
    escaped = folder_name.replace("'", "\\'")
    if parent_id:
        query = (
            f"title = '{escaped}' and "
            f"'{parent_id}' in parents and "
            f"mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )
    else:
        query = (
            f"title = '{escaped}' and "
            f"'root' in parents and "
            f"mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )

    files = drive.ListFile({"q": query}).GetList()
    if files:
        return files[0]["id"]
    return None


def create_folder(drive: GoogleDrive, folder_name: str, parent_id: str | None) -> str:
    metadata = {
        "title": folder_name,
        "mimeType": "application/vnd.google-apps.folder"
    }
    if parent_id:
        metadata["parents"] = [{"id": parent_id}]
    else:
        metadata["parents"] = [{"id": "root"}]

    folder = drive.CreateFile(metadata)
    folder.Upload()
    return folder["id"]


def get_or_create_folder(drive: GoogleDrive, folder_name: str, parent_id: str | None) -> str:
    existing_id = find_folder_in_parent(drive, folder_name, parent_id)
    if existing_id:
        return existing_id
    return create_folder(drive, folder_name, parent_id)


def upload_file_to_drive(
    drive: GoogleDrive,
    file_path: Path,
    parent_id: str,
) -> bool:
    escaped_title = file_path.name.replace("'", "\\'")
    existing = drive.ListFile({
        "q": (
            f"title = '{escaped_title}' and "
            f"'{parent_id}' in parents and trashed = false"
        )
    }).GetList()

    if existing:
        logging.info("Existe deja sur Drive: %s", file_path.name)
        return True

    gfile = drive.CreateFile({
        "title": file_path.name,
        "parents": [{"id": parent_id}]
    })
    gfile.SetContentFile(str(file_path))
    gfile.Upload()
    logging.info("Upload OK: %s", file_path)
    return True


def upload_tree_to_drive(
    local_root: Path,
    progress: dict,
    stop_event: threading.Event | None = None,
    selected_specialties: list[str] | None = None,
    progress_cb: Callable[[str, dict], Any] | None = None,
) -> None:
    drive = google_auth()

    root_id = get_or_create_folder(drive, ROOT_FOLDER_NAME, None)

    allowed = None
    if selected_specialties:
        allowed = {sanitize_name(n) for n in selected_specialties}

    def _iter_specialty_dirs() -> list[Path]:
        dirs = [p for p in local_root.iterdir() if p.is_dir()]
        if allowed is None:
            return sorted(dirs)
        return sorted(p for p in dirs if p.name in allowed)

    total_upload = 0
    for specialty_dir in _iter_specialty_dirs():
        if stop_event and stop_event.is_set():
            break
        for module_dir in sorted(p for p in specialty_dir.iterdir() if p.is_dir()):
            if stop_event and stop_event.is_set():
                break
            for file_path in sorted(p for p in module_dir.rglob("*") if p.is_file()):
                rel_path = _safe_rel_path(file_path, local_root)
                if rel_path not in progress["uploaded"]:
                    total_upload += 1

    if progress_cb:
        progress_cb("upload_total", {"total": total_upload})

    uploaded_done = 0

    for specialty_dir in _iter_specialty_dirs():
        if stop_event and stop_event.is_set():
            break
        specialty_id = get_or_create_folder(drive, specialty_dir.name, root_id)

        for module_dir in sorted(p for p in specialty_dir.iterdir() if p.is_dir()):
            if stop_event and stop_event.is_set():
                break
            module_id = get_or_create_folder(drive, module_dir.name, specialty_id)

            for file_path in sorted(p for p in module_dir.rglob("*") if p.is_file()):
                if stop_event and stop_event.is_set():
                    break
                rel_path = _safe_rel_path(file_path, local_root)
                if rel_path in progress["uploaded"]:
                    print(f"[SKIP UPLOAD] {file_path.name}")
                    continue
                try:
                    ok = upload_file_to_drive(drive, file_path, module_id)
                    if ok:
                        progress["uploaded"].append(rel_path)
                        save_progress(progress)
                        uploaded_done += 1
                        if progress_cb:
                            progress_cb("upload_progress", {
                                "done": uploaded_done,
                                "total": total_upload,
                            })
                except Exception as e:
                    logging.warning("Echec upload %s: %s", file_path, e)


def print_summary(summary: dict) -> None:
    print("\n===== RESUME =====")
    total_modules = 0
    total_files = 0

    for specialty, modules in summary.items():
        if not modules:
            continue

        print(f"\n[{specialty}]")
        for module, count in modules.items():
            total_modules += 1
            total_files += count
            print(f"  - {module}: {count} fichier(s)")

    print(f"\nTotal modules avec examens: {total_modules}")
    print(f"Total fichiers telecharges: {total_files}")


def _run_flow(
    do_upload: bool,
    stop_event: threading.Event | None = None,
    progress: dict | None = None,
    selected_specialties: list[str] | None = None,
    progress_cb: Callable[[str, dict], Any] | None = None,
    max_workers: int = 5,
    download_delay: float = DOWNLOAD_DELAY,
) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s"
    )

    local_root = Path(ROOT_FOLDER_NAME)
    ensure_dir(local_root)

    if progress is None:
        progress = load_progress()

    summary = download_all_exams(
        local_root,
        progress,
        stop_event=stop_event,
        selected_specialties=selected_specialties,
        progress_cb=progress_cb,
        max_workers=max_workers,
        download_delay=download_delay,
    )
    print_summary(summary)

    if do_upload and (not stop_event or not stop_event.is_set()):
        print("\nUpload vers Google Drive en cours...")
        upload_tree_to_drive(
            local_root,
            progress,
            stop_event=stop_event,
            selected_specialties=selected_specialties,
            progress_cb=progress_cb,
        )
        print("Upload terminé.")


class _QueueLogHandler(logging.Handler):
    def __init__(self, log_queue: queue.Queue) -> None:
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        self.log_queue.put(msg)


def run_gui() -> None:
    root = tk.Tk()
    root.title("Univdocs Downloader")
    root.geometry("900x600")

    log_queue: queue.Queue[str] = queue.Queue()
    ui_queue: queue.Queue[tuple[str, dict]] = queue.Queue()
    stop_event = threading.Event()

    toolbar = ttk.Frame(root, padding=10)
    toolbar.pack(fill=tk.X)

    options_frame = ttk.LabelFrame(root, text="Options", padding=10)
    options_frame.pack(fill=tk.X, padx=10, pady=(5, 0))

    threads_var = tk.IntVar(value=5)
    delay_var = tk.DoubleVar(value=DOWNLOAD_DELAY)

    ttk.Label(options_frame, text="Threads").grid(row=0, column=0, sticky=tk.W, padx=5, pady=2)
    threads_spin = ttk.Spinbox(options_frame, from_=1, to=16, textvariable=threads_var, width=6)
    threads_spin.grid(row=0, column=1, sticky=tk.W, padx=5, pady=2)

    ttk.Label(options_frame, text="Delay (s)").grid(row=0, column=2, sticky=tk.W, padx=5, pady=2)
    delay_scale = ttk.Scale(options_frame, from_=0.0, to=3.0, variable=delay_var)
    delay_scale.grid(row=0, column=3, sticky=tk.EW, padx=5, pady=2)
    delay_value = ttk.Label(options_frame, textvariable=delay_var)
    delay_value.grid(row=0, column=4, sticky=tk.W, padx=5, pady=2)

    options_frame.columnconfigure(3, weight=1)

    selection_frame = ttk.LabelFrame(root, text="Specialites", padding=10)
    selection_frame.pack(fill=tk.X, padx=10, pady=(5, 0))

    listbox = tk.Listbox(selection_frame, selectmode=tk.MULTIPLE, height=5, exportselection=False)
    for name in SPECIALTIES.keys():
        listbox.insert(tk.END, name)
    listbox.pack(side=tk.LEFT, fill=tk.X, expand=True)

    select_buttons = ttk.Frame(selection_frame)
    select_buttons.pack(side=tk.LEFT, padx=10)

    def select_all() -> None:
        listbox.select_set(0, tk.END)

    def clear_all() -> None:
        listbox.selection_clear(0, tk.END)

    ttk.Button(select_buttons, text="Select all", command=select_all).pack(fill=tk.X, pady=2)
    ttk.Button(select_buttons, text="Clear", command=clear_all).pack(fill=tk.X, pady=2)

    progress_frame = ttk.LabelFrame(root, text="Progress", padding=10)
    progress_frame.pack(fill=tk.X, padx=10, pady=10)

    specialty_label = ttk.Label(progress_frame, text="Specialite: -")
    specialty_label.pack(anchor=tk.W)
    specialty_bar = ttk.Progressbar(progress_frame, maximum=1, value=0)
    specialty_bar.pack(fill=tk.X, pady=(2, 8))

    module_label = ttk.Label(progress_frame, text="Module: -")
    module_label.pack(anchor=tk.W)
    module_bar = ttk.Progressbar(progress_frame, maximum=1, value=0)
    module_bar.pack(fill=tk.X, pady=(2, 8))

    exam_label = ttk.Label(progress_frame, text="Examens: -")
    exam_label.pack(anchor=tk.W)
    exam_bar = ttk.Progressbar(progress_frame, maximum=1, value=0)
    exam_bar.pack(fill=tk.X, pady=(2, 8))

    upload_label = ttk.Label(progress_frame, text="Upload: -")
    upload_label.pack(anchor=tk.W)
    upload_bar = ttk.Progressbar(progress_frame, maximum=1, value=0)
    upload_bar.pack(fill=tk.X, pady=(2, 0))

    speed_overall_label = ttk.Label(progress_frame, text="Speed (overall): 0.0 files/min")
    speed_overall_label.pack(anchor=tk.W, pady=(6, 0))
    speed_module_label = ttk.Label(progress_frame, text="Speed (module): 0.0 files/min")
    speed_module_label.pack(anchor=tk.W)

    speed_overall_start = [None]
    speed_overall_count = [0]
    speed_module_start = [None]
    speed_module_count = [0]

    text = tk.Text(root, wrap=tk.WORD, state=tk.DISABLED)
    text.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

    def append_log(message: str) -> None:
        text.configure(state=tk.NORMAL)
        text.insert(tk.END, message + "\n")
        text.see(tk.END)
        text.configure(state=tk.DISABLED)

    def poll_logs() -> None:
        while True:
            try:
                msg = log_queue.get_nowait()
            except queue.Empty:
                break
            append_log(msg)

        while True:
            try:
                event, payload = ui_queue.get_nowait()
            except queue.Empty:
                break

            if event == "specialty_start":
                specialty_label.config(
                    text=f"Specialite: {payload['name']} ({payload['index']}/{payload['total']})"
                )
                specialty_bar.config(maximum=max(payload["total"], 1))
                specialty_bar["value"] = payload["index"] - 1
            elif event == "specialty_done":
                specialty_bar["value"] = payload["index"]
            elif event == "module_total":
                module_bar.config(maximum=max(payload["total"], 1))
                module_bar["value"] = 0
            elif event == "module_start":
                module_label.config(
                    text=f"Module: {payload['name']} ({payload['index']}/{payload['total']})"
                )
                module_bar.config(maximum=max(payload["total"], 1))
                module_bar["value"] = payload["index"] - 1
                speed_module_start[0] = time.time()
                speed_module_count[0] = 0
                speed_module_label.config(text="Speed (module): 0.0 files/min")
            elif event == "exam_total":
                exam_label.config(text=f"Examens: 0/{payload['total']}")
                exam_bar.config(maximum=max(payload["total"], 1))
                exam_bar["value"] = 0
            elif event == "exam_progress":
                exam_label.config(text=f"Examens: {payload['done']}/{payload['total']}")
                exam_bar["value"] = payload["done"]
            elif event == "upload_total":
                upload_label.config(text=f"Upload: 0/{payload['total']}")
                upload_bar.config(maximum=max(payload["total"], 1))
                upload_bar["value"] = 0
            elif event == "upload_progress":
                upload_label.config(text=f"Upload: {payload['done']}/{payload['total']}")
                upload_bar["value"] = payload["done"]
            elif event == "speed_reset":
                speed_overall_start[0] = time.time()
                speed_overall_count[0] = 0
                speed_module_start[0] = None
                speed_module_count[0] = 0
                speed_overall_label.config(text="Speed (overall): 0.0 files/min")
                speed_module_label.config(text="Speed (module): 0.0 files/min")
            elif event == "files_downloaded":
                increment = int(payload.get("count", 0))
                speed_overall_count[0] += increment
                if speed_overall_start[0] is None:
                    speed_overall_start[0] = time.time()
                overall_elapsed = max(time.time() - speed_overall_start[0], 1.0)
                overall_speed = (speed_overall_count[0] / overall_elapsed) * 60.0
                speed_overall_label.config(text=f"Speed (overall): {overall_speed:.1f} files/min")

                speed_module_count[0] += increment
                if speed_module_start[0] is None:
                    speed_module_start[0] = time.time()
                module_elapsed = max(time.time() - speed_module_start[0], 1.0)
                module_speed = (speed_module_count[0] / module_elapsed) * 60.0
                speed_module_label.config(text=f"Speed (module): {module_speed:.1f} files/min")

        root.after(150, poll_logs)

    def set_running(running: bool) -> None:
        btn_download.config(state=tk.DISABLED if running else tk.NORMAL)
        btn_upload.config(state=tk.DISABLED if running else tk.NORMAL)
        btn_stop.config(state=tk.NORMAL if running else tk.DISABLED)

    def run_worker(do_upload: bool, selected: list[str]) -> None:
        stop_event.clear()
        progress = load_progress()
        max_workers = max(1, int(threads_var.get()))
        download_delay = max(0.0, float(delay_var.get()))
        ui_queue.put(("speed_reset", {}))
        _run_flow(
            do_upload,
            stop_event=stop_event,
            progress=progress,
            selected_specialties=selected,
            progress_cb=lambda e, p: ui_queue.put((e, p)),
            max_workers=max_workers,
            download_delay=download_delay,
        )
        log_queue.put("=== TERMINE ===")
        root.after(0, lambda: set_running(False))

    def start_download() -> None:
        selected = [listbox.get(i) for i in listbox.curselection()]
        if not selected:
            selected = list(SPECIALTIES.keys())
        set_running(True)
        threading.Thread(target=run_worker, args=(False, selected), daemon=True).start()

    def start_upload() -> None:
        selected = [listbox.get(i) for i in listbox.curselection()]
        if not selected:
            selected = list(SPECIALTIES.keys())
        set_running(True)
        threading.Thread(target=run_worker, args=(True, selected), daemon=True).start()

    def stop() -> None:
        stop_event.set()
        log_queue.put("[STOP] Arret demande, fin en cours...")

    btn_download = ttk.Button(toolbar, text="Download", command=start_download)
    btn_upload = ttk.Button(toolbar, text="Download + Upload", command=start_upload)
    btn_stop = ttk.Button(toolbar, text="Stop", command=stop)

    btn_download.pack(side=tk.LEFT, padx=5)
    btn_upload.pack(side=tk.LEFT, padx=5)
    btn_stop.pack(side=tk.LEFT, padx=5)

    set_running(False)

    handler = _QueueLogHandler(log_queue)
    handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logging.getLogger().handlers = []
    logging.getLogger().addHandler(handler)
    logging.getLogger().setLevel(logging.INFO)

    poll_logs()
    root.mainloop()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s"
    )

    print("1) Téléchargement local seulement")
    print("2) Téléchargement local + upload Google Drive")
    choice = input("Choix [1/2]: ").strip()

    do_upload = (choice == "2")
    _run_flow(do_upload, stop_event=None, progress=load_progress())


if __name__ == "__main__":
    if "--gui" in sys.argv:
        run_gui()
    else:
        main()