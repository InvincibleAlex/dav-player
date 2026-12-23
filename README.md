# DAV Player

Player local, în browser, pentru înregistrări `.dav` de pe DVR/NVR Dahua și compatibile (HCVR etc.): toate camerele odată, cu o cronologie pe 24 de ore ca într-un program de montaj.

*Local browser player for Dahua `.dav` DVR recordings: multi-camera grid, 24-hour timeline, lossless MP4 export. On Windows, download the ZIP and double-click `start server.cmd`. The interface is in Romanian.*

## Pornire (Windows 10/11)

1. **Code → Download ZIP**, apoi dezarhivează.
2. Dublu click pe **`start server.cmd`**. Prima pornire are nevoie de internet și durează câteva minute: dacă lipsește Python, îl ia de pe python.org și îl instalează doar pentru utilizatorul tău, fără drepturi de administrator.
3. În pagina care se deschide apasă **Alege folderul** și alege folderul cu înregistrări.

Lasă fereastra neagră deschisă cât folosești playerul. Dacă Windows avertizează că fișierul vine de pe internet: *More info → Run anyway*.

## Ce face

- Redare înainte și înapoi, cu viteză reglabilă, cadru cu cadru, pe zile; „Sari peste pauze”.
- Click pe o cameră: ecran mare. Rotița: zoom.
- **Selectează** camere și un interval pe cronologie și le salvează ca MP4, fără recomprimare.
- H.264 și H.265 (pentru H.265 browserul trebuie să știe formatul; Chrome și Edge îl redau pe majoritatea PC-urilor recente).
- Nu modifică și nu șterge înregistrările. Nimic nu se trimite pe internet.

## Cum recunoaște camerele

| Fișier | Camera |
|---|---|
| `..._ch3_main_20260101080000_20260101080130.dav` | Camera 3 |
| alt nume, într-un subfolder | numele subfolderului |
| alt nume, direct în folderul ales | canalul scris de DVR în fișier |

Două DVR-uri cu același număr de canal în nume trebuie ținute în foldere diferite și alese pe rând.

## De pe alt calculator din rețea

Butonul **Acces din rețea** arată adresa și codul. Sunt acceptate doar rețele private și Tailscale; Windows poate cere o dată permisiunea în firewall. Legătura este HTTP necriptat, deci folosește-o doar într-o rețea de încredere și nu deschide portul spre internet. Pentru un cod nou șterge `app/cod-acces.txt` și repornește.

## Limite

- Sunetul nu este redat.
- Pe Mac și Linux se poate porni cu `python3 app/server.py` (Python 3.9+), dar nu a fost testat.

Proiect independent, fără legătură cu Dahua Technology. Licență [MIT](LICENSE).
