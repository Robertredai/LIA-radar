<img width="3774" height="1878" alt="lia plats" src="https://github.com/user-attachments/assets/1e3eacf1-14f9-42c6-a3b4-2e8f4d2718f8" />
<img width="3774" height="1878" alt="kolla företag" src="https://github.com/user-attachments/assets/f9197596-5b20-4b6e-a316-2eabae225014" />
<img width="3774" height="1878" alt="importera företag" src="https://github.com/user-attachments/assets/1de9dcb5-a789-4829-b146-b654f6eb3411" />
<img width="3774" height="1874" alt="dashbord" src="https://github.com/user-attachments/assets/5e3da0e1-0349-41ab-b885-c0747a3f85f9" />
# LIA Radar

LIA Radar är en lokal webbapplikation för att hitta, granska och följa praktik- och traineeplatser inom IT-säkerhet. Den samlar in relevanta annonser och möjligheter i Sverige och lagrar ansökningsdata lokalt i SQLite.

Applikationen stöder riktade sökningar inom Blue Team, Red Team och andra områden inom IT-säkerhet, med lokala företagsprofiler, bevakning, materialgranskning samt export till CSV och databas.

## Funktioner

- Lokal datalagring med SQLite
- Matchning mot Blue Team, Red Team och allmänna IT-säkerhetsroller
- Insamling av annonser från JobTech/Platsbanken, RSS och webbkällor som användaren själv väljer
- Företagsprofiler och företagsbevakning
- Interaktiva kartor med Leaflet
- Lokal granskning av PDF-, Word-, Excel-, presentations-, text-, CSV-, HTML- och e-postmaterial
- Planering av möjligheter, statusar, anteckningar, påminnelser och CSV-export
- Stöd för schemalagd företagsbevakning via Windows Schemaläggaren

## Teknik

- Python och Flask
- SQLite
- Jinja-mallar
- HTML, CSS och JavaScript
- Leaflet för kartor
- Windows-batchfiler för lokal installation och schemalagd bevakning

## Projektstruktur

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

Den ursprungliga uppladdade ZIP-filen finns kvar bredvid det uppackade projektet.

## Snabbstart för Windows

1. Installera Python 3.11 eller senare och välj **Add python.exe to PATH** under installationen.
2. Öppna `LIA-Radar/Starta-LIA-Radar.bat`.
3. Startskriptet skapar eller uppdaterar den lokala miljön och öppnar applikationen på `http://127.0.0.1:5000`.

Låt terminalfönstret **LIA Radar - server** vara öppet medan du använder applikationen.

För fullständig dokumentation om installation och funktioner i Windows, se [`LIA-Radar/Programfiler/README.md`](LIA-Radar/Programfiler/README.md).

## Manuell installation

### Windows

```powershell
cd LIA-Radar\Programfiler
py -m venv venv
venv\Scripts\activate
py -m pip install --require-hashes -r requirements-windows.lock
python run.py
```

### Andra plattformar

```bash
cd LIA-Radar/Programfiler
python3 -m venv venv
source venv/bin/activate
python -m pip install --require-hashes -r requirements.lock
python run.py
```

Öppna `http://127.0.0.1:5000` i en webbläsare.

## Konfiguration

Applikationen körs som standard endast lokalt på datorn. Följande miljövariabler stöds:

| Variabel | Standardvärde | Syfte |
|---|---|---|
| `HOST` | `127.0.0.1` | Lokal bindningsadress. Adresser som tillåter fjärråtkomst avvisas. |
| `PORT` | `5000` | Webbserverns port |
| `DEBUG` | `0` | Felsökningsläge är avstängt |
| `LIA_RADAR_SECRET_KEY` | Genereras vid start | Stabil sessionsnyckel för Flask |
| `LIA_RADAR_SERPAPI_KEY` | Inte angiven | Valfri SerpApi-nyckel. Windows Credential Manager används av applikationen när det är tillgängligt. |

Lägg inte in API-nycklar eller lokala databasfiler i GitHub-arkivet. Hantering av SerpApi-data och valfri lagring av API-nycklar beskrivs i applikationens README-fil.

## Testning

Kör testsviten från `LIA-Radar/Programfiler`:

```bash
python -m pytest
```

## Data och integritet

- Applikationens data lagras lokalt i `data/lia_radar.db`.
- Projektet innehåller inga applikationsdatabaser eller inloggningsuppgifter.
- Externa webbsidor och API:er används endast för de insamlingsfunktioner som du själv aktiverar eller kör.
- Importerade filer behandlas lokalt och de ursprungliga uppladdade filerna sparas inte.

## Säkerhet

Applikationen är avsedd för lokal användning. Formulär använder CSRF-skydd, bindning till loopback-adress är begränsad, importerade URL:er valideras, adresser till privata nätverk blockeras och beroenden är versionslåsta med hashkontrollerade kravfiler.
