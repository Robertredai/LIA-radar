# LIA Radar

LIA Radar is a local web application for discovering, reviewing, and tracking internship and trainee opportunities in IT security. It collects relevant postings in Sweden and stores application data locally in SQLite.

The application supports focused searches across Blue Team, Red Team, and other IT security roles, with local company profiles, monitoring, material review, and CSV/database exports.

## Features

- Local SQLite data storage
- Blue Team, Red Team, and general IT security matching
- JobTech/Platsbanken, RSS, and user-selected web source collection
- Company profiles and company monitoring
- Interactive maps with Leaflet
- Local PDF, Word, Excel, presentation, text, CSV, HTML, and email material review
- Opportunity planning, statuses, notes, reminders, and CSV export
- Windows Task Scheduler support for scheduled company checks

## Technology

- Python and Flask
- SQLite
- Jinja templates
- HTML, CSS, and JavaScript
- Leaflet for maps
- Windows batch scripts for local setup and scheduled monitoring

## Project layout

```text
.
├── LIA-Radar/
│   ├── Starta-LIA-Radar.bat
│   └── Programfiler/
│       ├── app/
│       ├── static/
│       ├── templates/
│       ├── tests/
│       ├── README.md
│       ├── requirements.in
│       ├── requirements.lock
│       ├── requirements.txt
│       ├── requirements-windows.in
│       ├── requirements-windows.lock
│       └── run.py
└── första versionen lia.zip
```

The original uploaded ZIP is retained alongside the extracted project.

## Windows quick start

1. Install Python 3.11 or newer and select **Add python.exe to PATH**.
2. Open `LIA-Radar/Starta-LIA-Radar.bat`.
3. The start script creates or updates the local environment and opens the application at `http://127.0.0.1:5000`.

Keep the `LIA Radar - server` terminal window open while using the application.

For the full Windows setup and feature documentation, see [`LIA-Radar/Programfiler/README.md`](LIA-Radar/Programfiler/README.md).

## Manual installation

### Windows

```powershell
cd LIA-Radar\Programfiler
py -m venv venv
venv\Scripts\activate
py -m pip install --require-hashes -r requirements-windows.lock
python run.py
```

### Other platforms

```bash
cd LIA-Radar/Programfiler
python3 -m venv venv
source venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
python run.py
```

Open `http://127.0.0.1:5000` in a browser.

## Configuration

The application runs on loopback by default. Supported environment variables are:

| Variable | Default | Purpose |
|---|---:|---|
| `HOST` | `127.0.0.1` | Local bind address; remote bind addresses are rejected |
| `PORT` | `5000` | Local web server port |
| `DEBUG` | `0` | Debug mode is disabled |
| `LIA_RADAR_SECRET_KEY` | Generated at startup | Stable Flask session key |
| `LIA_RADAR_SERPAPI_KEY` | Not set | Optional SerpApi key; Windows Credential Manager is used by the application when available |

Do not commit API keys or local database files. SerpApi data handling and optional key storage are documented in the application README.

## Testing

Run the test suite from `LIA-Radar/Programfiler`:

```bash
python -m pytest
```

## Data and privacy

- Application data is stored locally under `data/lia_radar.db`.
- The project does not include application database data or credentials.
- External pages and APIs are used only for collection features that you enable or run.
- File imports are processed locally and original uploaded files are not retained.

## Security

The application is intended for local use. Forms use CSRF protection, loopback binding is restricted, imported URLs are validated, private network targets are blocked, and dependencies are pinned with hash-locked requirement files.
