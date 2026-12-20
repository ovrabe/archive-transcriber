# Nasazení soukromého archivu na Google Cloud Run

Tato kuchařka popisuje nasazení webového prohlížeče (`prohlizec.py --web`) na Google Cloud Run s uložením dat v soukromém Google Cloud Storage (GCS) bucketu a přihlašováním přes Firebase Auth (Google Sign-In + whitelist e-mailů `ALLOWED_EMAILS`).

## 1. Architektura a odhad nákladů (~0 Kč/měs.)

- **Docker image (`Dockerfile`):** neobsahuje žádné fotografie ani přepisy (`.dockerignore` striktně vylučuje `inbox/`, `hotovo/`, `web_nahledy/`, `ground_truth/` a `.env`).
- **Google Cloud Storage (`GCS_BUCKET`):** ukládá zmenšené webové náhledy (`web_nahledy/`, max 2000 px) a výstupy (`hotovo/` včetně `korpus.db`, `*.json`, `aliasy.json`).
  - **Pozor na region pro Always Free:** bezplatná kvóta GCS (5 GB úložiště + 100 GB odchozího přenosu měsíčně) platí v standardních amerických regionech (`us-central1`, `us-east1`, `us-west1`). Pokud zvolíte evropský region (např. `europe-west3` Frankfurt nebo `europe-west1` Belgie) kvůli nižší latenci, účtuje se úložiště nad rámec Always Free (pro ~1–2 GB dat přibližně 0,5–1 Kč měsíčně).
- **Cloud Run:** bezstavová služba s `--min-instances=0` a `--max-instances=1`. Při nepoužívání spí za 0 Kč; probuzení trvá zhruba 2–4 s. Jedna instance také zaručuje konzistenci lokální cache `korpus.db` a denního limitu dotazů (`ASK_DAILY_LIMIT`).
- **Autentizace (`auth.py`):** místo placeného HTTPS Load Balanceru s GCP IAP (~18–20 USD/měs.) používá aplikace Firebase Google Sign-In a podepsanou `HttpOnly; Secure; SameSite=Lax` cookie (`archiv_session`).

---

## 2. Vytvoření GCP projektu, zapnutí API a soukromého GCS bucketu

Předpoklad: nainstalované [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) a přihlášení přes `gcloud auth login`.

```bash
export PROJECT_ID="muj-archiv-project"      # zvolte vlastní unikátní ID projektu
export REGION="us-central1"               # nebo europe-west3 pro Evropu
export BUCKET="muj-archiv-data"           # globálně unikátní název bucketu

gcloud projects create "$PROJECT_ID" --name="Archivni prepis"
gcloud config set project "$PROJECT_ID"
# Propojte projekt s fakturačním účtem v GCP Console (Cloud Run i GCS Free Tier ho vyžadují)

gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  storage.googleapis.com \
  secretmanager.googleapis.com \
  identitytoolkit.googleapis.com
```

Vytvořte soukromý bucket se zákazem veřejného přístupu:

```bash
gcloud storage buckets create "gs://$BUCKET" \
  --location="$REGION" \
  --default-storage-class=STANDARD \
  --uniform-bucket-level-access \
  --public-access-prevention
```

---

## 3. Příprava a nahrání dat do GCS

### Doporučený způsob: `nasad_data.py`

Skript [nasad_data.py](../nasad_data.py) vytvoří webové náhledy do `web_nahledy/`, stáhne z GCS případné úpravy `aliasy.json` z webového UI, přestaví `korpus.db`, dopočítá embeddingy a teprve poté bezpečně synchronizuje data:

```bash
# Kontrola velikosti a případných konfliktů aliasů bez nahrání:
.venv/bin/python nasad_data.py --bucket "gs://$BUCKET" --dry-run

# Ostrá synchronizace (vytvoří náhledy, sladí aliasy, přestaví korpus.db a nahraje do GCS):
.venv/bin/python nasad_data.py --bucket "gs://$BUCKET"
```

### Ruční synchronizace přes `gcloud storage rsync`

Pokud chcete data nahrát nebo zkontrolovat ručně (stejné příkazy používá i `nasad_data.py`):

```bash
# 1. Webové náhledy (max 2000 px vygenerované přes nahledy.py)
gcloud storage rsync -r \
  --exclude='(^|/)(\.DS_Store|.*\.tmp)$' \
  web_nahledy "gs://$BUCKET/web_nahledy"

# 2. Výstupy, korpus.db a aliasy.json (bez lokálního HTML prohlížeče, dávky, exportů a dočasných souborů)
gcloud storage rsync -r \
  --exclude='(^|/)(\.DS_Store|_nahledy/.*|prohlizec\.html|_davka\.json|.*\.md|.*\.csv|.*\.tmp|.*\.db-(wal|shm|journal))$' \
  hotovo "gs://$BUCKET/hotovo"
```

> **Pozor při ručním rsyncu:** pokud uživatel v cloudu sloučil entity v *Síti vztahů*, změna je uložená v `gs://$BUCKET/hotovo/aliasy.json`. Před ručním nahráním z počítače ji vždy nejprve stáhněte, nebo použijte `nasad_data.py`, který sloučení provede automaticky. Pokud v bucketu z dřívějška zůstal `_davka.json` (příp. `.md`/`.csv`), odstraňte ho ručně z `gs://$BUCKET/hotovo/`.

---

## 4. Nastavení Firebase projektu a Google Sign-In

1. Otevřete [Firebase Console](https://console.firebase.google.com/) → **Add project** → vyberte **existující Google Cloud projekt** (`$PROJECT_ID`).
2. V levém menu přejděte do **Build → Authentication → Get started**.
3. Na záložce **Sign-in method** zapněte poskytovatele **Google**, nastavte e-mail podpory a uložte.
4. V **Project settings (ozubené kolečko) → General → Your apps** přidejte webovou aplikaci (`</>`), pojmenujte ji např. `Archiv Web`.
5. Zkopírujte konfigurační hodnoty pro proměnné prostředí:
   - `FIREBASE_API_KEY` (`apiKey`)
   - `FIREBASE_AUTH_DOMAIN` (`authDomain`, obvykle `<project-id>.firebaseapp.com`)
   - `FIREBASE_PROJECT_ID` (`projectId`)
   - `FIREBASE_APP_ID` (`appId`)
6. Po prvním nasazení Cloud Run (krok 6) nezapomeňte přidat výslednou doménu služby (`*.run.app` bez `https://`) do **Authentication → Settings → Authorized domains**, jinak Google Sign-In popup odmítne přihlášení.

---

## 5. Tajemství v Secret Manageru a service account

Vygenerujte silný tajný klíč pro podepisování session cookies (`SESSION_SECRET`) a uložte ho spolu s `GEMINI_API_KEY` (pro RAG „Zeptej se archivu“) do Secret Manageru:

```bash
# Náhodný 32bajtový hexadecimální klíč pro SESSION_SECRET
openssl rand -hex 32 | tr -d '\n' | gcloud secrets create archiv-session-secret --data-file=-

# Gemini API klíč (vložte svůj skutečný klíč místo XXX)
printf '%s' 'AIzaSy...' | gcloud secrets create archiv-gemini-key --data-file=-
```

Vytvořte vyhrazený service account s minimálními právy (pouze přístup k bucketu a k těmto dvěma tajemstvím):

```bash
export SA_NAME="archiv-web-sa"
export SA_EMAIL="${SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud iam service-accounts create "$SA_NAME" \
  --display-name="Archivni prohlizec Cloud Run"

# Čtení a zápis objektů v našem bucketu (zápis je potřeba pro ukládání aliasy.json z UI)
gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
  --member="serviceAccount:${SA_EMAIL}" \
  --role="roles/storage.objectUser"

# Přístup ke dvěma tajemstvím
for SECRET in archiv-session-secret archiv-gemini-key; do
  gcloud secrets add-iam-policy-binding "$SECRET" \
    --member="serviceAccount:${SA_EMAIL}" \
    --role="roles/secretmanager.secretAccessor"
done
```

---

## 6. Nasazení na Google Cloud Run

```bash
export ALLOWED_EMAILS="vas.email@gmail.com,manzelka@gmail.com"
export FIREBASE_API_KEY="AIza..."
export FIREBASE_APP_ID="1:123456:web:abcdef"

gcloud run deploy archivni-listiny \
  --source . \
  --region="$REGION" \
  --service-account="$SA_EMAIL" \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=1 \
  --memory=512Mi \
  --cpu=1 \
  --timeout=120 \
  --set-env-vars="^|^AUTH_MODE=firebase|FIREBASE_PROJECT_ID=${PROJECT_ID}|FIREBASE_API_KEY=${FIREBASE_API_KEY}|FIREBASE_AUTH_DOMAIN=${PROJECT_ID}.firebaseapp.com|FIREBASE_APP_ID=${FIREBASE_APP_ID}|ALLOWED_EMAILS=${ALLOWED_EMAILS}|GCS_BUCKET=gs://${BUCKET}|GCS_SYNC_IMAGES=lazy|ASK_DAILY_LIMIT=50|SESSION_COOKIE_SECURE=true" \
  --set-secrets="SESSION_SECRET=archiv-session-secret:latest,GEMINI_API_KEY=archiv-gemini-key:latest"
```

> **Proč `--allow-unauthenticated`:** Cloud Run tak pustí HTTP požadavky na naši aplikaci, která zobrazí čistou přihlašovací obrazovku *Přihlásit se účtem Google*. Veškerá data, obrázky, `.docx` exporty i API endpointy chrání `auth.py` (vrací `401` bez platné podepsané cookie a `403` pro nepovolené Google účty). Pokud byste použili `--no-allow-unauthenticated`, Google Cloud by vyžadoval IAM přihlášení ještě před zobrazením přihlašovací stránky.

Po dokončení vypíše příkaz URL služby, např. `https://archivni-listiny-xyz-uc.a.run.app`. Přidejte její doménu (`archivni-listiny-xyz-uc.a.run.app`) v Firebase Console do **Authentication → Settings → Authorized domains**.

---

## 7. Ověření po nasazení a pravidelná aktualizace dat

### Kontrolní seznam po nasazení

1. Bez přihlášení:
   - `curl -i https://<VAS-CLOUD-RUN-URL>/api/records` musí vrátit **`401 Unauthorized`**.
   - `curl -i https://<VAS-CLOUD-RUN-URL>/web_nahledy/listina1.jpg` musí vrátit **`401 Unauthorized`**.
   - `curl -i https://<VAS-CLOUD-RUN-URL>/healthz` vrátí **`200 {"status":"ok"}`**.
2. V prohlížeči:
   - Otevřete URL služby – zobrazí se jen karta **Přihlásit se účtem Google** (zdrojový HTML kód stránky neobsahuje žádné přepisy ani metadata).
   - Přihlaste se účtem mimo `ALLOWED_EMAILS` → zobrazí se chyba oprávnění (`403`).
   - Přihlaste se povoleným účtem → načtou se listiny, obrázky, **Síť vztahů**, **Časová osa**, export `.docx` i **Zeptej se archivu** (s ukazatelem zbývajícího denního limitu).
   - Vyzkoušejte sloučení aliasu v **Síti vztahů** a ověřte v GCS, že se aktualizoval `hotovo/aliasy.json`.

### Přidání nových přepsaných listin

1. Lokálně zpracujte nové fotky přes `prepis.py` (a případně `vztahy.py`).
2. Nahrajte aktualizovaná data do bucketu:
   ```bash
   .venv/bin/python nasad_data.py --bucket "gs://$BUCKET"
   ```
3. Pokud kontejner zrovna běží a chcete nová data načíst okamžitě bez čekání na studený start, zavolejte v přihlášeném prohlížeči (nebo s platnou cookie) `POST /api/sync`, případně udělejte nový deploy / restart revize.

---

## 8. Řešení nejčastějších problémů

- **`auth/unauthorized-domain` v prohlížeči:** přidejte přesnou doménu Cloud Run (bez `https://`) do Firebase Console → Authentication → Settings → Authorized domains.
- **`401` i po přihlášení v prohlížeči:** zkontrolujte, zda má služba nastaveno `SESSION_COOKIE_SECURE=true` pro HTTPS (na lokálním `http://127.0.0.1` bez TLS musí být `SESSION_COOKIE_SECURE=false`).
- **`503` při uložení aliasu do GCS:** zkontrolujte, že service account má na bucketu roli `roles/storage.objectUser` (ne jen `objectViewer`).
- **Chybějící obrázky po otevření listiny:** ověřte, že v bucketu leží soubory přímo pod `web_nahledy/<název>.jpg` (bez podsložek) a název odpovídá poli `image` (nebo `<image>.jpg`) v `hotovo/*.json`.
- **Vyčerpaný denní limit RAG (`429`):** upravte hodnotu `ASK_DAILY_LIMIT` (nebo nastavte `0` pro vypnutí limitu) přes `gcloud run services update archivni-listiny --update-env-vars="ASK_DAILY_LIMIT=100"`.
