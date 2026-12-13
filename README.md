# Monitor rynkowy

Darmowy, publiczny dashboard rynkowy po polsku (makro, ceny, wyniki, insiderzy, newsy, kalendarz, sentyment). Czysto rynkowy: **nie zawiera żadnych danych osobistych** ani informacji o czyichkolwiek pozycjach.

- Strona: statyczny `index.html` (czysty HTML/CSS/JS, wykresy jako własne SVG, zero zewnętrznych skryptów, zero cookies i trackerów; jedyny zapis w przeglądarce to wybrany motyw w `localStorage`).
- Dane: `scripts/fetch_data.py` (tylko biblioteka standardowa Pythona) zapisuje `data/data.json`.
- Automat: GitHub Actions (`.github/workflows/update.yml`) pobiera dane, commituje `data.json` i publikuje stronę na GitHub Pages.

## Włączenie GitHub Pages (3 kroki)

1. Wgraj repozytorium na GitHuba (gałąź `main`).
2. **Settings → Pages → Build and deployment → Source: GitHub Actions.**
3. **Actions → „Aktualizacja danych i publikacja” → Run workflow.** Po ok. 3–5 minutach strona będzie pod adresem `https://monitor-rynkowy.github.io/`.

Jeśli w kroku 3 pojawi się błąd uprawnień przy zapisie `data.json`: **Settings → Actions → General → Workflow permissions → Read and write permissions → Save**.

Opcjonalnie (zalecane przez SEC): **Settings → Secrets and variables → Actions → Variables → New repository variable**, nazwa `SEC_USER_AGENT`, wartość np. `Monitor rynkowy twoj@email.pl`. Bez tego skrypt używa ogólnego opisu i SEC może czasem odrzucać zapytania.

## Automatyczny post na Discord (opcjonalnie)

Po zamknięciu sesji USA (pon–pt, przebieg o 21:15 UTC) skrypt wysyła na kanał Discorda podsumowanie dnia z linkiem do strony.

1. Discord: **Ustawienia kanału → Integracje → Webhooki → Nowy webhook** → nazwij go (np. „Monitor rynkowy”) → **Kopiuj adres URL webhooka**.
2. GitHub: **Settings → Secrets and variables → Actions → New repository secret**, nazwa `DISCORD_WEBHOOK_URL`, wartość: skopiowany adres.
3. Test: **Actions → „Aktualizacja danych i publikacja” → Run workflow**, w polu „Wyślij testowy post” wpisz `tak`.

Adres webhooka jest sekretem GitHuba – nie trafia do kodu, `data.json` ani logów. Bez sekretu nic nie jest wysyłane.

## Funkcje strony

- Duży wykres S&P 500 / NQ / Nasdaq 100 (1M, 6M, 1R, 5L) z podglądem wartości po najechaniu.
- Liczby animują się przy wczytaniu, a strona co 5 minut sprawdza nowe dane – zmienione wartości krótko „błyskają”.
- **Karta dnia** (`#karta`): obrazek 1080×1080 do pobrania jako PNG i wrzucenia na Discord.
- Zakładka **ETF** (USA i UCITS) ze zwrotami 1 rok, CAGR 3 i 5 lat.
- **Kalkulator** procentu składanego (z podatkiem Belki) i DCA na prawdziwej historii S&P 500 – liczony w przeglądarce, nic nie jest zapisywane.
- Na telefonie zakładki są na dole ekranu.

## Harmonogram

- pon–pt, co godzinę 13:15–21:15 UTC (sesja USA; ok. 14:15–22:15 czasu polskiego zimą),
- poza tym co 6 godzin (także weekendy),
- oraz po każdym pushu zmian w kodzie i ręcznie przez „Run workflow”.

Uwaga: GitHub może opóźniać zadania cron o kilka–kilkanaście minut. GitHub wyłącza harmonogram po 60 dniach bez aktywności, ale workflow przy każdym przebiegu sam go ponownie włącza (krok „Utrzymaj harmonogram włączony”).

**Koszt: 0 zł.** Dla publicznych repozytoriów GitHub Actions i Pages są darmowe bez limitu minut. Odwiedzający pobierają tylko statyczny plik, więc ruch nie zwiększa kosztów ani liczby zapytań do API.

## Źródła danych (wszystkie bez kluczy API)

| Dane | Źródło główne | Zapas |
|---|---|---|
| Stopa Fed | FRED `DFEDTARL`/`DFEDTARU` (+ `FEDFUNDS`) | NY Fed Markets API (EFFR + przedział docelowy) |
| Rentowność 10Y | FRED `DGS10` | US Treasury (oficjalne CSV), potem Yahoo `^TNX` |
| CPI | FRED `CPIAUCSL` | BLS Public API v1 (`CUSR0000SA0`, bez klucza), potem DBnomics |
| EUR/USD | EBC (kurs referencyjny) | Yahoo `EURUSD=X` |
| Fear & Greed akcje | CNN (`production.dataviz.cnn.io`) | – |
| Fear & Greed krypto | alternative.me (pełna historia) | – |
| Ceny, średnie, RSI, wykresy | Yahoo Finance chart API (v8) | `query2` zamiast `query1` |
| Wyniki, konsensus EPS, daty raportów | Yahoo Finance (`quoteSummary` + `fundamentals-timeseries`) | – |
| CAPEX 2026 | ręczne zestawienie z komunikatów spółek (`scripts/capex_2026.json`) | – |
| Insiderzy | SEC EDGAR (Form 4, 90 dni) | – |
| Newsy rynkowe | RSS: CNBC, MarketWatch, Bloomberg, Yahoo Finance, Fed | – |
| Newsy krypto | RSS: CoinDesk, Cointelegraph | – |
| Kalendarz | Fed (FOMC), BLS (`bls.ics`, a przy blokadzie strony HTML CPI/Employment Situation), daty wyników z Yahoo | – |
| BTC on-chain | CoinGecko (dominacja, wolumen, kapitalizacja), mempool.space (hash rate, trudność, opłaty) | blockchain.com (hash rate) |
| Indeksy świata, kontrakty NQ/ES/YM/RTY, DXY, surowce, sektory SPDR, VIX9D/VIX3M/VIX6M | Yahoo Finance chart API | – |
| Polska: USD/PLN, EUR/PLN, CHF/PLN, WIG20, stopa NBP | Yahoo Finance, NBP (`static.nbp.pl` XML) | WIG20: Stooq |
| Krzywa rentowności i spread 10L−2L | US Treasury (CSV) | – |
| Liderzy Nasdaq 100 i szerokość rynku | lista spółek z Wikipedii + Yahoo spark | pojedyncze notowania Yahoo |
| Sezonowość, obsunięcia od szczytów | Yahoo Finance (historia miesięczna) | – |
| Wycena (P/E, CAPE, stopa zysków i dywidendy) | multpl.com | – |
| Put/Call ratio | Cboe (statystyki dzienne) | – |
| Krypto top 10, dominacja | CoinGecko | – |
| Dane makro USA na 2 tygodnie (z prognozami) | Forex Factory (`nfs.faireconomy.media`, JSON) | – |
| Strach a zwroty | Yahoo `^GSPC`, `^VIX`, `BTC-USD` + alternative.me | – |

### Decyzje i zastępstwa (domyślne ustawienia)

- **Wszystko działa w chmurze (GitHub Actions).** FRED często nie odpowiada z serwerów GitHuba, dlatego stopa Fed, 10Y i CPI mają zapasowe źródła oficjalne (NY Fed, US Treasury, BLS API). Po pierwszym timeoucie FRED skrypt od razu przechodzi na zapasy.
- **Szata graficzna** wzorowana na materiałach Gustavo Academy (font Lato z cdn.jsdelivr.net, akcent koralowy i fioletowy).

- **OpenInsider → SEC EDGAR.** OpenInsider nie ma API i blokuje automaty; dane Form 4 pochodzą wprost z SEC (te same dane, źródło pierwotne). Pokazujemy transakcje rynkowe (kupno P / sprzedaż S), a po przełączeniu – wszystkie typy (opcje, podatek, darowizny).
- **Newsy krypto z CoinGecko → RSS CoinDesk i Cointelegraph.** Publiczne API CoinGecko nie udostępnia newsów bez płatnego klucza.
- **Tłumaczenie nagłówków:** darmowy, nieoficjalny endpoint Google Translate bez klucza. Nagłówek RSS jest już jednym zdaniem, więc „streszczenie” = tłumaczenie nagłówka. Gdy tłumaczenie nie działa, pokazujemy oryginał z oznaczeniem **EN**.
- **Konsensus przychodów za miniony kwartał:** brak darmowego źródła bez klucza – pokazujemy przychody faktyczne i dynamikę r/r, konsensus EPS oraz konsensus przychodów i EPS na bieżący kwartał (Yahoo).
- **CAPEX:** brak darmowego API z prognozami – liczby wpisane ręcznie z linkami do źródeł (stan na 5.12.2026). Do aktualizacji po każdym sezonie wyników w `scripts/capex_2026.json`.
- **Odliczanie CPI / NFP:** BLS blokuje serwery GitHuba, więc terminy publikacji są wpisane ręcznie w `scripts/terminy_usa.json` (do grudnia 2027). Uzupełnić, gdy BLS opublikuje harmonogram na kolejny rok. Terminy FOMC pobierane są automatycznie ze strony Fed.
- **„Strach a zwroty”:** S&P 500 i VIX – zamknięcia miesięczne od 1990 r.; BTC i Crypto F&G – dane dzienne od 2018 r. Zwroty bez dywidend. Historia, nie prognoza.
- **Gdy źródło nie odpowiada:** pole ma wartość `null`, strona pokazuje „brak danych” i czas ostatniej udanej aktualizacji tego źródła (`sources.*.last_ok` w `data.json`). Żadnych danych przykładowych.
- **Test lokalny (5.12.2026): 27/30 źródeł OK.** Nie działały: SEC EDGAR (403 – SEC wymaga prawdziwego kontaktu w `SEC_USER_AGENT`, patrz wyżej), BLS (403 – blokuje automaty, więc w kalendarzu brak dat CPI/rynku pracy, dopóki BLS nie odpowie z GitHub Actions), RSS CoinDesk (429 – limit zapytań). Yahoo wymaga krótkiego User-Agenta (`Mozilla/5.0`), FRED – jawnego UA skryptu; skrypt robi to automatycznie.
- Kolory zielony/czerwony oznaczają wyłącznie wzrost/spadek. Czas na stronie: Europe/Warsaw.

## Uruchomienie lokalne

```bash
python3 scripts/fetch_data.py         # zapisuje data/data.json
python3 -m http.server 8000           # http://localhost:8000
```

Zmienna `DEBUG=1` wypisuje pełne błędy źródeł.

---

Dane informacyjne, nie porada inwestycyjna.
