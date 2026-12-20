# LIA Radar – IT-säkerhet

Lokal webbapp för att samla **LIA och praktik** inom tre IT-säkerhetsinriktningar. All data lagras lokalt i SQLite. **Appen skapar inga fiktiva exempelposter**: databasen fylls bara av godkända källträffar och sådant du själv lägger in.

Databasen skapas lokalt som `data/lia_radar.db` i huvudmappen bredvid `Programfiler` när appen startas första gången. ZIP-filen innehåller ingen databasfil och skriver därför inte över en databas som redan finns om du packar upp uppdateringen i samma huvudmapp. Innan en befintlig databas behöver ett schema tilläggas skapas och integritetskontrolleras en SQLite-backup bredvid databasen (`data/lia_radar.pre-migration-*.db`). Säkerhetskopian lämnas kvar även efter migreringen.

## Starta med dubbelklick (Windows 11)

1. Installera Python 3.11 eller senare från <https://www.python.org/downloads/> och kryssa i **Add python.exe to PATH**.
2. Packa upp ZIP-filen i en ren mapp. I huvudmappen finns bara startfilen och mappen `Programfiler`.
3. Om du vill behålla en befintlig databas: kopiera den gamla mappen `data` till den nya huvudmappen bredvid startfilen innan du startar.
4. Dubbelklicka på **`Starta-LIA-Radar.bat`** i huvudmappen. Öppna inte eller flytta filer ur `Programfiler`.
5. Vid första starten installeras appens paket automatiskt (internetanslutning behövs då).
6. Webbläsaren öppnas på <http://127.0.0.1:5000>.

Låt fönstret **LIA Radar - server** vara öppet när du använder appen. Stäng det för att avsluta. Nästa gång räcker det att dubbelklicka på startfilen igen.

## Bevaka tre IT-säkerhetsinriktningar

- **Blue Team:** SOC, SIEM, incident response, incidenthantering, threat hunting och security operations.
- **Red Team:** penetration testing/pentest, ethical hacking, vulnerability assessment, sårbarhetstestning och security testing.
- **Övrig IT-säkerhet:** nätverkssäkerhet/network security, cloud security/molnsäkerhet, informationssäkerhet och IT-säkerhetsanalys.

Automatisk insamling söker efter **LIA, praktik och internship** inom samtliga områden. En annons måste ha tydlig LIA-/praktiksignal i rubriken eller rollbeskrivningen; vanliga anställningsannonser ska inte importeras som LIA. Första lanseringsversionen omfattar inte juniorjobb; gamla juniorposter och automatiskt importerade poster utan LIA-signal rensas vid uppdatering.

Relevansfiltret kräver säkerhetssignal i rubriken eller i rollbeskrivningens arbetsuppgifter; en säkerhetskompetens som bara förekommer i krav-/meritlistor räcker inte för JobTech-annonser. Senioritet som anges i inledningen fångas även när rubriken saknar ordet Senior. För JobTech vägs tydligt rubricerade arbetsgivar-/kundbeskrivningar och frivilliga meriter inte in som jobbspecifika säkerhetskrav. Praktisk introduktionsutbildning räknas inte som LIA; generiska IT-supportroller behöver en tydlig säkerhetsspecialisering. JobTech-annonser som är borttagna, passerat sista publicerings-/ansökningsdatum eller har publiceringsdatum framåt i tiden filtreras bort. Seniora roller och tydligt orelaterade yrkesrubriker blockeras, samtidigt som bredare engelska och svenska säkerhetsfrågor används för att öka täckningen.

## Datakällor

- **JobTech API / Platsbanken:** Arbetsförmedlingens officiella API, kostnadsfritt och utan nyckel. Riktade standardfrågor på svenska och engelska kompletteras med användarens egna sökord. JobTech söks med upp till 100 träffar per fråga, API:ts skydd mot falska negativa sökresultat och yrkesgruppssökning för IT-säkerhetsspecialister; yrkesgruppssökningen hämtar även efterföljande sidor (inom API:ts offsetgräns) så att äldre öppna annonser inte tappas efter första sidan. Borttagna, utgångna och ännu ej publicerade annonser filtreras bort.
- **Riktade RSS-sökningar (Google/Bing):** jobb-/praktikträffar filtreras med samma relevansregler.
- **Egna RSS-flöden:** kan läggas till under Inställningar och filtreras på samma sätt.
- **Valda jobb-/LIA-sidor:** Inställningar låter dig hantera offentliga listningssidor och enskilda annonser. Endast aktiva sidor i listan hämtas under sökningen; den tidigare breda listan med 49 jobbportaler crawlas inte längre. Atea-annonsen “Spontanansökan för LIA - Region Mitt” är förifylld som en enskild annons och, enligt användarens instruktion, sparas automatiskt i LIA-möjligheter. Direktsparning kan stängas av per källa. Du kan ändra, pausa eller ta bort den; borttagna förifyllda poster läggs inte tillbaka vid nästa start. Platsbanken täcks fortsatt av JobTech, aktiverade RSS-flöden fortsätter, och företagsskanningen är separat. Webbplatser kan blockera hämtning eller kräva JavaScript; appen respekterar robots.txt, URL-/SSRF-säkerhetskontroller och sajtens svar, och kringgår inte begränsningar. SerpApi används inte.


Vid programstart körs dagens sökning automatiskt i bakgrunden (högst en gång per kalenderdag, samt en ny engångskörning när uppdaterade sökregler installeras): vanliga RSS-/JobTech-källor, aktiva valda jobb-/LIA-sidor, kostnadsfria riktade Google News-flöden för bevakade företag och skanning av karriär- samt event/webinarsidor på företagswebbplatser. Valda sidor och bevakade företag kontrolleras efter att grundsökningen startat. Källor med direktsparning hamnar i möjlighetslistan; övriga webbträffar visas på startsidan och i sökningen som obekräftade kandidater tills du granskar dem. JobTech-frågorna körs parallellt med en begränsad samtidighet för snabbare resultat. Knappen **Ny sökning** kör samma typ av sökning manuellt; om en sökning redan körs begär appen avbrott och startar en ny direkt efter att den pågående nätverkshämtningen avslutats. **Avbryt sökning** stoppar pågående arbete mellan hämtningar; redan hämtade resultat behålls. Sidan uppdateras automatiskt när grundsökningen (RSS/JobTech) är klar så att jobb visas direkt medan de långsammare webb- och företagsskanningarna fortsätter; sidan uppdateras igen när hela körningen är klar. Nya webbannonser visas som obekräftade kandidater i vanliga sökningen och måste granskas och rättas innan de sparas som möjligheter. Dubblettkontroll hindrar samma annons från att importeras igen. Körlogg finns under Inställningar. Under **Inställningar → Bevakning & matchning** kan du granska standardorden och lägga till egna ord/fraser separat per säkerhetsområde och LIA/praktik. Egna fraser matchas bokstavligt mot rubrik och beskrivning och används som extra Platsbanken-frågor (högst 20 extra frågor per sökning).

**🔔 Företagsbevakning** kan aktiveras från en företagsprofil. Välj ett sökintervall på 1, 3, 6, 12 eller 24 månader; standard är 6 månader. Valet sparas och används både vid manuell och schemalagd körning. Riktade flöden söker efter jobb/praktik och event; bevakningen samlar inte längre företagsnyheter eller artiklar. Karriärsidor kontrolleras för företag i registret som har en webbplatsadress. Högst 100 företagswebbplatser kontrolleras per körning, med upp till tolv sidhämtningar per företag. Relevanta jobbdetaljlänkar kan följas till externa rekryteringsplattformar; URL:er valideras och robots.txt respekteras. Träffar visas som obekräftade signaler för granskning i Events & Webinars och Jobb & praktik. Valfri SerpApi-nyckel aktiverar ytterligare Google-sökträffar, även offentligt indexerade LinkedIn-länkar; själva LinkedIn-sidorna hämtas inte. Du kan skapa uppföljningspåminnelser; en schemalagd körning kan visa Windows-notiser när du är inloggad.

RSS-bevakning fungerar utan API-nyckel. SerpApi är valfri och innebär att företagsnamn och sökfrågor skickas till leverantören; dess [villkor](https://serpapi.com/legal) anger lagring av sökdata i upp till 31 dagar. [Prislistan](https://serpapi.com/pricing) kan ändras. Nyckeln sparas i Windows Credential Manager, inte i SQLite. Lokal gräns är 200 API-anrop per månad som standard och appen aktiverar ingen automatisk betalning. Lägg till nyckeln på sidan **🔔 Företagsbevakning**.

För automatisk daglig körning startar du appen en gång så att databasschemat uppdateras, bevakar de företag du vill följa och kör sedan `Installera-Foretagsbevakning.bat`. Det skapar en Windows Task Scheduler-uppgift kl. 08:00. Windows-toastnotiser kräver att du är inloggad; uppdateringarna finns alltid kvar i appen. `Ta-bort-Foretagsbevakning.bat` tar bort uppgiften. Utan schemaläggning körs bevakningen bara när du trycker på **Kontrollera bevakade företag**.

## Huvudmeny och funktioner

| Sida | Innehåll |
|---|---|
| **Översikt** | Senaste möjligheter ovanför Företagsbevakning; företagsöversiktskartan och sparknapparna är borttagna |
| **LIA / praktik** | Egen arbetsyta med statusöversikt, sök/filter, sortering, prioritering, möjlighet att lägga till egna träffar, egna anteckningar, valfri företagskoppling samt fliken Borttagna |
| **Sök nu** | Hitta och granska träffar inom Blue Team, Red Team eller Övrig IT-säkerhet |
| **Nya fynd** | Samlad kö för väntande webb-/företagsträffar och nya möjligheter med sökning, inriktningsfilter, sortering och separat sidindelning per lista |
| **Företag** | Gemensamt företagsregister, profiler, återkommande signaler, sök/filter och redigering. Från registerlistan kan hela registret, med samtliga företagskolumner inklusive kontaktuppgifter, koordinater och anteckningar, laddas ner som PDF oberoende av aktiva filter. |
| **Företagskarta** | Interaktiv karta baserad på företagsregistrets koordinater |
| **🔔 Företagsbevakning** | Jobb/praktik och Events & Webinars med status-/kategorifilter och sortering; som standard visas bara aktiva bevakade företag, med val att växla till alla företag |
| **Importera material** | Lägg dokument och länkar i en lokal granskningskorg och spara granskade företagssignaler |
| **Inställningar** | Källor, RSS-flöden, standard- och egna sök-/matchningsord, körlogg med möjlighet att försöka igen per felande källa samt export av möjligheter som CSV och nedladdning av databasbackup |

**Företag** samlar importerade signaler, jobbträffar och Företagsbevakningens jobb-, praktik- och eventträffar på respektive företagsprofil. Från profilen kan du starta en riktad sökning för just det företaget, även om det inte är globalt bevakat. Du kan söka, filtrera på län, sortera och visa företag med återkommande signaler. Gatuadress, kontaktperson, roll, e-post och telefon kan sparas i profilen. Exakta namn-/webbplatsmatchningar kräver att du granskar valet; profiler sammanfogas aldrig automatiskt. Koordinater är frivilliga och kan markeras som exakta eller ungefärliga. När en profil tas bort blir länkade poster kvar utan företagskoppling.

**LIA / praktik** har en planerarflik med statusöversikt, sök/filter, sortering, prioritering, kompakta annonskort och egna anteckningar. Annonsens fulltext sparas inte i möjlighetslistan; rubrik och källänk räcker. När du lägger till en egen möjlighet kan du direkt ange egna anteckningar och datum, och planneraren visar tydligt om en annons är gammal eller om sista ansökningsdag passerat. I varje möjlighet kan du koppla den till ett befintligt företag eller skapa en ny företagsprofil direkt därifrån; den länkade posten visas sedan i företagets profil. Du kan också lägga en daterad uppföljningspåminnelse på en enskild möjlighet; den visas på möjlighetskortet och under Nästa steg på Översikt och kan markeras som klar.

**Importera material** tar emot flera PDF-, DOCX-, XLSX-, PPTX-, TXT-, Markdown-, CSV-, HTML- och exporterade EML-e-postfiler samt länkar. Filer extraheras lokalt i minnet; original sparas inte. Importen känner igen arbetsgivartabeller i XLSX/CSV och tydligt märkta arbetsgivarblock eller tabeller i textbaserade PDF:er. Upp till 500 arbetsgivarrader med webbplats, gatuadress, ort/län, kontaktperson, roll, e-post, telefon och anteckningar kan granskas och sparas i en enda batch. Exakta befintliga matchningar föreslås; endast tomma profilfält fylls automatiskt, befintliga uppgifter skrivs inte över och konflikter läggs i anteckningar. Granskning och rättning sker före sparning. Extraherad text lagras lokalt i granskningskorgen tills du sorterar eller avvisar den. Max 10 filer per import, 8 MB per fil och 20 MB totalt. Skannade PDF:er behöver OCR och hanteras inte automatiskt. Offentliga HTTP(S)-sidor hämtas bara efter en användaråtgärd, med storleksgräns, skydd mot privata nätverksadresser och kontroll av robots.txt. LinkedIn hämtas inte automatiskt; länkar som skickas in sparas som manuella referenser för granskning. Sökningar i webbläsare/APIs ingår inte i denna importfunktion.

**Företagskarta** använder koordinaterna i företagsprofilerna. Leaflet 1.9.4 (BSD 2-Clause, licens i `static/vendor/leaflet/LICENSE`) ligger lokalt i appen; kartplattor laddas från OpenStreetMap när kartan visas, så kartor kräver internetanslutning. OSM-attribution visas i kartan. Kartan förhämtar eller laddar inte områden för offlinebruk. En markör kräver latitud och longitud; företagsnamn eller gatuadress ensamma räcker inte. Koordinater anges manuellt i profilen och sparas bara när du sparar profilen. Företagsnamn och adress visas fortfarande i företagsregistret och i listan över företag utan kartposition.

## Manuell installation (alternativ)

```powershell
py -m venv venv
venv\Scripts\activate
py -m pip install --require-hashes -r requirements-windows.lock
python run.py
```

Öppna sedan <http://127.0.0.1:5000>.

## Lokal säkerhet

- Appen startar normalt på `127.0.0.1` och debug-läge är av som standard.
- Formulär som ändrar data skyddas med CSRF-token. Sessionsnyckeln hämtas från `LIA_RADAR_SECRET_KEY`; om den saknas skapas en stark tillfällig nyckel vid uppstart.
- Filimport skriver inte originalfiler till disk, begränsar storlek och accepterar bara utvalda filtyper. Extraherad text sparas lokalt tills den granskas/avvisas.
- Länkhämtning är användarstyrd och begränsad till offentliga HTTP(S)-sidor; privata nätverksadresser blockeras och robots.txt kontrolleras. Vissa webbplatser, inklusive LinkedIn, kräver manuell textimport.
- Beroenden är versions- och hash-låsta i `requirements-windows.lock` (Windows, inklusive notifieringar/nyckelring) och `requirements.lock` (övriga plattformar). `requirements.txt` är en hash-krävande Windows-genväg till Windows-låset. `requirements.in` och `requirements-windows.in` är indata för att uppdatera låsen.
- Säkerhetsåtgärder minskar risk men kan inte garantera att programvara är helt fri från sårbarheter. Håll Python och beroenden uppdaterade och ta backup av `data/lia_radar.db` före större uppgraderingar.
