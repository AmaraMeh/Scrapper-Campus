import os
import re
import time
import json
import logging
import sys
import threading
import queue
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Any
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

import tkinter as tk
from tkinter import ttk


BASE_URL = "https://www.univdocs.com"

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

PROGRESS_FILE = "progress.json"
LINK_OUTPUT_FILE = "drive_links.json"


def load_progress() -> dict:
    if os.path.exists(PROGRESS_FILE):
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if "links" not in data:
                data["links"] = []
            return data
    return {"links": []}


def save_progress(progress: dict) -> None:
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump(progress, f, indent=2)


def sanitize_name(name: str) -> str:
    name = re.sub(r"[\\/:*?\"<>|]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name[:180] if name else "Sans nom"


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


def build_drive_file_link(file_id: str) -> str:
    return f"https://drive.google.com/file/d/{file_id}/preview"


def build_drive_folder_link(folder_id: str) -> str:
    return f"https://drive.google.com/drive/folders/{folder_id}"


def write_links_json(links: list[dict]) -> None:
    with open(LINK_OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(links, f, indent=2)


def collect_exam_links(
    title: str,
    href: str,
    specialty_name: str,
    module_name: str,
    progress: dict,
    links_seen: set[str],
    lock: threading.Lock,
    request_delay: float,
    stop_event: threading.Event | None = None,
) -> list[str]:
    if stop_event and stop_event.is_set():
        return []

    found_links: list[str] = []

    univdocs_file_id = extract_drive_file_id_from_univdocs_page(href)
    if univdocs_file_id:
        found_links.append(build_drive_file_link(univdocs_file_id))

    if not found_links and "drive.google.com" in href:
        if "/folders/" in href:
            folder_id = extract_drive_id_from_drive_url(href)
            if folder_id:
                found_links.append(build_drive_folder_link(folder_id))
        else:
            drive_id = extract_drive_id_from_drive_url(href)
            if drive_id:
                found_links.append(build_drive_file_link(drive_id))

    if not found_links and "univdocs.com" in href:
        try:
            soup = get_soup(href)
            for a in soup.select("a[href]"):
                link = normalize_link(a.get("href", "").strip())
                if "drive.google.com" not in link:
                    continue
                if "/folders/" in link:
                    folder_id = extract_drive_id_from_drive_url(link)
                    if folder_id:
                        found_links.append(build_drive_folder_link(folder_id))
                else:
                    drive_id = extract_drive_id_from_drive_url(link)
                    if drive_id:
                        found_links.append(build_drive_file_link(drive_id))
        except Exception as e:
            logging.warning("Echec lecture page examen %s: %s", title, e)

    if not found_links:
        logging.warning("Lien Drive introuvable pour '%s' -> %s", title, href)
        return []

    new_links: list[str] = []
    new_items: list[dict] = []
    with lock:
        for link in found_links:
            if link in links_seen:
                continue
            links_seen.add(link)
            item = {
                "specialty": specialty_name,
                "module": module_name,
                "title": title,
                "source": href,
                "link": link,
            }
            progress["links"].append(item)
            new_links.append(link)
            new_items.append(item)
        if new_links:
            save_progress(progress)
            write_links_json(progress["links"])

    if request_delay > 0:
        time.sleep(request_delay)

    return new_links


def collect_all_links(
    progress: dict,
    stop_event: threading.Event | None = None,
    max_workers: int = 5,
    selected_specialties: list[str] | None = None,
    progress_cb: Callable[[str, dict], Any] | None = None,
    request_delay: float = DOWNLOAD_DELAY,
) -> dict:
    summary = {}
    links_seen = set(item.get("link") for item in progress.get("links", []) if isinstance(item, dict))
    lock = threading.Lock()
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

            link_count = 0

            def _task(exam_title: str, exam_href: str) -> int:
                if stop_event and stop_event.is_set():
                    return 0
                try:
                    links = collect_exam_links(
                        exam_title,
                        exam_href,
                        specialty_name,
                        module_name,
                        progress,
                        links_seen,
                        lock,
                        request_delay,
                        stop_event,
                    )
                    if progress_cb and links:
                        progress_cb("links_collected", {"count": len(links)})
                    return len(links)
                except Exception as e:
                    logging.warning(
                        "Erreur collecte lien exam '%s' (%s): %s",
                        exam_title, exam_href, e,
                    )
                    return 0

            exam_done = 0
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                futures = [executor.submit(_task, t, h) for t, h in exam_links]
                for f in as_completed(futures):
                    if stop_event and stop_event.is_set():
                        break
                    link_count += f.result()
                    exam_done += 1
                    if progress_cb:
                        progress_cb("exam_progress", {
                            "done": exam_done,
                            "total": len(exam_links),
                        })

            if link_count > 0:
                summary[specialty_name][module_name] = link_count

        if progress_cb:
            progress_cb("specialty_done", {
                "name": specialty_name,
                "index": s_index,
                "total": total_specialties,
            })

    return summary


def print_summary(summary: dict) -> None:
    print("\n===== RESUME =====")
    total_modules = 0
    total_links = 0

    for specialty, modules in summary.items():
        if not modules:
            continue

        print(f"\n[{specialty}]")
        for module, count in modules.items():
            total_modules += 1
            total_links += count
            print(f"  - {module}: {count} lien(s)")

    print(f"\nTotal modules avec examens: {total_modules}")
    print(f"Total liens collectes: {total_links}")


def _run_flow(
    stop_event: threading.Event | None = None,
    progress: dict | None = None,
    selected_specialties: list[str] | None = None,
    progress_cb: Callable[[str, dict], Any] | None = None,
    max_workers: int = 5,
    request_delay: float = DOWNLOAD_DELAY,
) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s"
    )

    if progress is None:
        progress = load_progress()

    summary = collect_all_links(
        progress,
        stop_event=stop_event,
        selected_specialties=selected_specialties,
        progress_cb=progress_cb,
        max_workers=max_workers,
        request_delay=request_delay,
    )
    print_summary(summary)
    print(f"\nLiens enregistres dans: {LINK_OUTPUT_FILE}")


class _QueueLogHandler(logging.Handler):
    def __init__(self, log_queue: queue.Queue) -> None:
        super().__init__()
        self.log_queue = log_queue

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        self.log_queue.put(msg)


def run_gui() -> None:
    root = tk.Tk()
    root.title("Univdocs Link Collector")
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

    speed_overall_label = ttk.Label(progress_frame, text="Speed (overall): 0.0 links/min")
    speed_overall_label.pack(anchor=tk.W, pady=(6, 0))
    speed_module_label = ttk.Label(progress_frame, text="Speed (module): 0.0 links/min")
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
            elif event == "speed_reset":
                speed_overall_start[0] = time.time()
                speed_overall_count[0] = 0
                speed_module_start[0] = None
                speed_module_count[0] = 0
                speed_overall_label.config(text="Speed (overall): 0.0 links/min")
                speed_module_label.config(text="Speed (module): 0.0 links/min")
            elif event == "links_collected":
                increment = int(payload.get("count", 0))
                speed_overall_count[0] += increment
                if speed_overall_start[0] is None:
                    speed_overall_start[0] = time.time()
                overall_elapsed = max(time.time() - speed_overall_start[0], 1.0)
                overall_speed = (speed_overall_count[0] / overall_elapsed) * 60.0
                speed_overall_label.config(text=f"Speed (overall): {overall_speed:.1f} links/min")

                speed_module_count[0] += increment
                if speed_module_start[0] is None:
                    speed_module_start[0] = time.time()
                module_elapsed = max(time.time() - speed_module_start[0], 1.0)
                module_speed = (speed_module_count[0] / module_elapsed) * 60.0
                speed_module_label.config(text=f"Speed (module): {module_speed:.1f} links/min")

        root.after(150, poll_logs)

    def set_running(running: bool) -> None:
        btn_collect.config(state=tk.DISABLED if running else tk.NORMAL)
        btn_stop.config(state=tk.NORMAL if running else tk.DISABLED)

    def run_worker(selected: list[str]) -> None:
        stop_event.clear()
        progress = load_progress()
        max_workers = max(1, int(threads_var.get()))
        request_delay = max(0.0, float(delay_var.get()))
        ui_queue.put(("speed_reset", {}))
        _run_flow(
            stop_event=stop_event,
            progress=progress,
            selected_specialties=selected,
            progress_cb=lambda e, p: ui_queue.put((e, p)),
            max_workers=max_workers,
            request_delay=request_delay,
        )
        log_queue.put("=== TERMINE ===")
        root.after(0, lambda: set_running(False))

    def start_collect() -> None:
        selected = [listbox.get(i) for i in listbox.curselection()]
        if not selected:
            selected = list(SPECIALTIES.keys())
        set_running(True)
        threading.Thread(target=run_worker, args=(selected,), daemon=True).start()

    def stop() -> None:
        stop_event.set()
        log_queue.put("[STOP] Arret demande, fin en cours...")

    btn_collect = ttk.Button(toolbar, text="Collect Links", command=start_collect)
    btn_stop = ttk.Button(toolbar, text="Stop", command=stop)

    btn_collect.pack(side=tk.LEFT, padx=5)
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

    _run_flow(stop_event=None, progress=load_progress())


if __name__ == "__main__":
    if "--gui" in sys.argv:
        run_gui()
    else:
        main()