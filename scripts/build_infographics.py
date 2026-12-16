"""Vygeneruje čisté bez-fotkové infografiky do assets/ pomocí HTML + headless Chrome.

Všechny ukázky používají výhradně smyšlený příklad (Kocourkov, 1624), nikdy skutečné
archiválie ani fotografie z inbox/.

Spuštění:
    .venv/bin/python scripts/build_infographics.py
"""
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

COMMON_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0;
  background: #faf7f1;
  color: #2b2620;
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.serif { font-family: Georgia, "Times New Roman", serif; }
"""

HERO_HTML = f"""<!DOCTYPE html>
<html lang="cs"><head><meta charset="utf-8"><style>{COMMON_CSS}
body {{ width: 1200px; height: 675px; padding: 54px 60px; display: grid; grid-template-columns: 1.05fr 0.95fr; gap: 46px; align-items: center; overflow: hidden; }}
.tag {{ display: inline-flex; align-items: center; gap: 8px; font-size: 15px; font-weight: 600; color: #8a5a2b; letter-spacing: .01em; margin-bottom: 18px; }}
.tag .dot {{ width: 9px; height: 9px; border-radius: 50%; background: #8a5a2b; }}
h1 {{ font-family: Georgia, serif; font-size: 48px; line-height: 1.12; margin: 0 0 18px; font-weight: 700; letter-spacing: -0.015em; }}
.hl {{ display: inline-block; background: #8a5a2b; color: #ffffff; padding: 2px 13px 5px; border-radius: 8px; transform: rotate(-0.8deg); }}
.sub {{ font-size: 19px; line-height: 1.5; color: #5c5349; margin: 0 0 28px; max-width: 520px; }}
.metrics {{ display: flex; align-items: center; gap: 14px; margin-bottom: 30px; flex-wrap: wrap; }}
.price-pill {{ background: #fbf1d9; border: 1.5px solid #e2c578; color: #784f00; font-weight: 700; font-size: 19px; padding: 7px 14px; border-radius: 10px; }}
.metric-note {{ font-size: 14.5px; color: #6e6459; }}
.pills {{ display: flex; gap: 10px; flex-wrap: wrap; }}
.pill {{ padding: 8px 15px; border-radius: 999px; font-size: 14px; font-weight: 700; }}
.p1 {{ background: #ffffff; border: 1.5px solid #d8cab5; color: #2b2620; }}
.p2 {{ background: #fbf1d9; border: 1.5px solid #e2c578; color: #784f00; }}
.p3 {{ background: #f3e8da; border: 1.5px solid #d4b796; color: #70441c; }}
.p4 {{ background: #2f5d3a; color: #ffffff; }}

.card-wrap {{ position: relative; }}
.doc-card {{
  background: #ffffff; border: 1.5px solid #dfd3c0; border-radius: 16px;
  padding: 26px 28px; box-shadow: 0 18px 40px rgba(43, 38, 32, 0.08);
}}
.doc-head {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 1.5px dashed #dfd3c0; padding-bottom: 12px; margin-bottom: 14px; }}
.doc-title {{ font-weight: 700; font-size: 13px; letter-spacing: .06em; color: #8a5a2b; text-transform: uppercase; }}
.doc-badge {{ background: #e8f1eb; color: #2f5d3a; font-size: 12px; font-weight: 600; padding: 3px 9px; border-radius: 999px; }}
.fake-ms {{
  background: #f8f4ec; border: 1px solid #e7dcc9; border-radius: 10px; padding: 12px 14px; margin-bottom: 14px;
}}
.ms-label {{ font-size: 11px; color: #7a7066; text-transform: uppercase; letter-spacing: .05em; margin-bottom: 5px; }}
.ms-lines {{ font-family: Georgia, serif; font-style: italic; font-size: 15.5px; line-height: 1.5; color: #4a4035; }}
.ms-mark {{ background: #fbf1d9; color: #9a6a00; padding: 0 4px; border-radius: 4px; font-style: normal; font-weight: 600; }}
.arrow-down {{ text-align: center; font-size: 13px; color: #8a5a2b; font-weight: 600; margin: 6px 0 10px; }}
.out-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-bottom: 12px; }}
.mini {{ background: #faf7f1; border: 1px solid #e6dfd3; border-radius: 10px; padding: 10px 12px; }}
.mini .k {{ font-size: 11px; color: #7a7066; text-transform: uppercase; letter-spacing: .04em; margin-bottom: 2px; }}
.mini .v {{ font-size: 13.5px; font-weight: 600; color: #2b2620; }}
.rel-box {{ background: #2b2620; color: #faf7f1; border-radius: 10px; padding: 12px 14px; font-size: 13px; line-height: 1.45; }}
.rel-box .rk {{ color: #e2c578; font-weight: 600; font-size: 11.5px; text-transform: uppercase; letter-spacing: .05em; margin-bottom: 4px; }}
.cite {{ display: inline-block; margin-top: 6px; background: #413930; color: #f3e8da; padding: 2px 8px; border-radius: 6px; font-size: 12px; }}
</style></head><body>
  <div>
    <div class="tag"><span class="dot"></span>archivni-prepis · Gemini + Claude + GraphRAG</div>
    <h1>Ze 17. století do databáze a <span class="hl">sítě vztahů.</span></h1>
    <p class="sub">Automatický přepis rukopisů, český překlad, sémantické vazby i ověřitelné dotazy nad korpusem — lokálně na vašem počítači.</p>
    <div class="metrics">
      <span class="price-pill">~0,033 USD / strana</span>
      <span class="metric-note">měřeno v dávkovém režimu (−50 % API ceny)</span>
    </div>
    <div class="pills">
      <span class="pill p1">1 přepis</span>
      <span class="pill p2">2 kontrola</span>
      <span class="pill p3">3 korpus &amp; graf</span>
      <span class="pill p4">4 dotaz &amp; Word</span>
    </div>
  </div>
  <div class="card-wrap">
    <div class="doc-card">
      <div class="doc-head">
        <span class="doc-title">Smyšlená ukázka · ukazka_1624.jpg</span>
        <span class="doc-badge">bez archivních fotek</span>
      </div>
      <div class="fake-ms">
        <div class="ms-label">1. Doslovný přepis s nejistými místy</div>
        <div class="ms-lines">„…Ja Jan Nowotny Purkmistr prziegal dwadceti beček soli za <span class="ms-mark">250 fl. r[enskych]</span>…“</div>
      </div>
      <div class="arrow-down">↓  kontrola, překlad, entity a vztahy do korpus.db</div>
      <div class="out-grid">
        <div class="mini"><div class="k">Osoba a role</div><div class="v">Jan Novotný · pisatel</div></div>
        <div class="mini"><div class="k">Místo &amp; datum</div><div class="v">Kocourkov · 1624-03-12</div></div>
      </div>
      <div class="rel-box">
        <div class="rk">Extrahovaný vztah + odpověď RAG</div>
        Obec Kocourkov <b>— dluží 250 zl. →</b> Solní úřad
        <div><span class="cite mono">[ukazka_1624.jpg:ř.3]</span></div>
      </div>
    </div>
  </div>
</body></html>"""

STEPS_HTML = f"""<!DOCTYPE html>
<html lang="cs"><head><meta charset="utf-8"><style>{COMMON_CSS}
body {{ width: 1200px; height: 430px; padding: 40px 54px; overflow: hidden; }}
h2 {{ font-family: Georgia, serif; font-size: 31px; margin: 0 0 28px; font-weight: 700; display: flex; align-items: center; gap: 10px; }}
.hl {{ background: #8a5a2b; color: #ffffff; padding: 2px 12px 4px; border-radius: 8px; display: inline-block; transform: rotate(-0.6deg); }}
.grid {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 18px; }}
.card {{
  background: #ffffff; border: 1.5px solid #e0d6c7; border-radius: 14px;
  padding: 22px 20px; box-shadow: 0 10px 24px rgba(43, 38, 32, 0.05);
  display: flex; flex-direction: column; min-height: 274px;
}}
.num {{ width: 38px; height: 38px; border-radius: 50%; display: grid; place-items: center; font-weight: 700; font-size: 16px; margin-bottom: 14px; }}
.n1 {{ border: 2px solid #2b2620; color: #2b2620; }}
.n2 {{ background: #fbf1d9; border: 1.5px solid #e2c578; color: #784f00; }}
.n3 {{ background: #8a5a2b; color: #ffffff; }}
.n4 {{ background: #2f5d3a; color: #ffffff; }}
.title {{ font-size: 20px; font-weight: 700; margin-bottom: 10px; padding-bottom: 10px; border-bottom: 1.5px dashed #dfd3c0; }}
.desc {{ font-size: 14.5px; line-height: 1.48; color: #4d453d; margin-bottom: auto; }}
.cmd {{ margin-top: 14px; background: #2b2620; color: #f6ede2; border-radius: 8px; padding: 8px 11px; font-size: 12.5px; }}
</style></head><body>
  <h2>Jak to funguje: čtyři kroky, <span class="hl">zdroj máte pod kontrolou.</span></h2>
  <div class="grid">
    <div class="card">
      <div class="num n1">1</div>
      <div class="title">Přepis</div>
      <div class="desc">Gemini přečte rukopis v plném rozlišení; nejistá čtení označí <code>[?]</code>.</div>
      <div class="cmd mono">prepis.py / davka.py</div>
    </div>
    <div class="card">
      <div class="num n2">2</div>
      <div class="title">Kontrola a překlad</div>
      <div class="desc">Claude zkontroluje text proti fotce, rozepíše zkratky, přeloží a vypíše sporná místa.</div>
      <div class="cmd mono">PageAnalysis · JSON</div>
    </div>
    <div class="card">
      <div class="num n3">3</div>
      <div class="title">Korpus a vztahy</div>
      <div class="desc">Vytáhne osoby, místa, částky i vazby „kdo–jak–komu“ do lokální SQLite <code>korpus.db</code>.</div>
      <div class="cmd mono">korpus.py + rag.py</div>
    </div>
    <div class="card">
      <div class="num n4">4</div>
      <div class="title">Síť, RAG a export</div>
      <div class="desc">Interaktivní graf, časová osa, chat s citacemi na řádky i export do Wordu.</div>
      <div class="cmd mono">prohlizec.py --web</div>
    </div>
  </div>
</body></html>"""

GRAPH_RAG_HTML = f"""<!DOCTYPE html>
<html lang="cs"><head><meta charset="utf-8"><style>{COMMON_CSS}
body {{ width: 1200px; height: 610px; padding: 40px 54px; overflow: hidden; }}
h2 {{ font-family: Georgia, serif; font-size: 29px; margin: 0 0 6px; font-weight: 700; }}
.lead {{ font-size: 15.5px; color: #6e6459; margin: 0 0 24px; }}
.cols {{ display: grid; grid-template-columns: 1.08fr 0.92fr; gap: 24px; }}
.panel {{
  background: #ffffff; border: 1.5px solid #dfd3c0; border-radius: 14px;
  padding: 20px 22px; box-shadow: 0 12px 28px rgba(43, 38, 32, 0.06);
  height: 448px; display: flex; flex-direction: column;
}}
.phead {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }}
.ptitle {{ font-size: 16px; font-weight: 700; color: #2b2620; }}
.pchip {{ font-size: 12px; background: #f3e8da; color: #8a5a2b; padding: 3px 10px; border-radius: 999px; font-weight: 600; white-space: nowrap; }}
.graph-box {{ background: #faf7f1; border: 1px solid #e6dfd3; border-radius: 10px; flex: 1; display: grid; place-items: center; }}
.qbox {{ background: #f3ece1; border-radius: 10px; padding: 11px 14px; font-size: 14.5px; font-weight: 600; margin-bottom: 14px; color: #2b2620; }}
.abox {{ background: #faf7f1; border: 1px solid #e6dfd3; border-radius: 10px; padding: 14px 16px; font-size: 14px; line-height: 1.55; margin-bottom: 14px; }}
.cit {{ display: inline-block; background: #8a5a2b; color: #ffffff; padding: 1px 7px; border-radius: 5px; font-size: 12px; font-weight: 600; }}
.passage {{ background: #fbf1d9; border: 1px solid #e2c578; border-radius: 10px; padding: 12px 14px; margin-top: auto; }}
.passage .pt {{ font-size: 11.5px; font-weight: 700; color: #784f00; text-transform: uppercase; letter-spacing: .04em; margin-bottom: 4px; }}
.passage .pb {{ font-family: Georgia, serif; font-size: 13.5px; color: #2b2620; line-height: 1.45; }}
</style></head><body>
  <h2>Co přináší databáze korpus.db v prohlížeči (--web)</h2>
  <p class="lead">Ukázka sítě vztahů a hybridního GraphRAG dotazování nad smyšleným příkladem (žádné reálné archiválie).</p>
  <div class="cols">
    <div class="panel">
      <div class="phead">
        <span class="ptitle">Síť vztahů („kdo – jak – komu“)</span>
        <span class="pchip">aliasy.json + korpus.db</span>
      </div>
      <div class="graph-box">
        <svg width="540" height="340" viewBox="0 0 540 340" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#8a5a2b"/>
            </marker>
          </defs>
          <!-- Hrany -->
          <line x1="150" y1="88" x2="365" y2="88" stroke="#8a5a2b" stroke-width="2" marker-end="url(#arr)"/>
          <rect x="202" y="66" width="112" height="20" rx="5" fill="#fff"/>
          <text x="258" y="80" font-size="12" fill="#8a5a2b" font-weight="600" text-anchor="middle">dluží 250 zl.</text>

          <line x1="115" y1="120" x2="115" y2="238" stroke="#6e6459" stroke-width="1.8" marker-end="url(#arr)"/>
          <rect x="44" y="168" width="142" height="20" rx="5" fill="#fff"/>
          <text x="115" y="182" font-size="12" fill="#5c5349" font-weight="600" text-anchor="middle">purkmistr v</text>

          <line x1="358" y1="268" x2="196" y2="268" stroke="#2f5d3a" stroke-width="1.8" marker-end="url(#arr)"/>
          <rect x="234" y="246" width="84" height="20" rx="5" fill="#fff"/>
          <text x="276" y="260" font-size="12" fill="#2f5d3a" font-weight="600" text-anchor="middle">písař v</text>

          <line x1="425" y1="120" x2="198" y2="245" stroke="#8a5a2b" stroke-width="1.6" stroke-dasharray="5 4" marker-end="url(#arr)"/>
          <rect x="242" y="176" width="136" height="20" rx="5" fill="#faf7f1"/>
          <text x="310" y="190" font-size="11.5" fill="#6e6459" font-weight="600" text-anchor="middle">dodávka 20 beček soli</text>

          <!-- Uzly -->
          <rect x="34" y="56" width="160" height="62" rx="12" fill="#ffffff" stroke="#8a5a2b" stroke-width="2"/>
          <text x="114" y="83" font-size="13.5" font-weight="700" fill="#2b2620" text-anchor="middle">Jan Novotný</text>
          <text x="114" y="102" font-size="11.5" fill="#6e6459" text-anchor="middle">Osoba · pisatel</text>

          <rect x="368" y="56" width="150" height="62" rx="12" fill="#f3e8da" stroke="#8a5a2b" stroke-width="1.8"/>
          <text x="443" y="83" font-size="13.5" font-weight="700" fill="#2b2620" text-anchor="middle">Solní úřad</text>
          <text x="443" y="102" font-size="11.5" fill="#8a5a2b" text-anchor="middle">Instituce · věřitel</text>

          <rect x="34" y="242" width="160" height="62" rx="12" fill="#e8f1eb" stroke="#2f5d3a" stroke-width="1.8"/>
          <text x="114" y="269" font-size="13.5" font-weight="700" fill="#2b2620" text-anchor="middle">Kocourkov</text>
          <text x="114" y="288" font-size="11.5" fill="#2f5d3a" text-anchor="middle">Místo vydání · 1624</text>

          <rect x="360" y="242" width="158" height="62" rx="12" fill="#ffffff" stroke="#d8cab5" stroke-width="1.8"/>
          <text x="439" y="269" font-size="13.5" font-weight="700" fill="#2b2620" text-anchor="middle">Jakub Král</text>
          <text x="439" y="288" font-size="11.5" fill="#6e6459" text-anchor="middle">Osoba · svědek</text>
        </svg>
      </div>
    </div>
    <div class="panel">
      <div class="phead">
        <span class="ptitle">Zeptej se archivu (GraphRAG)</span>
        <span class="pchip">FTS5 + embeddingy + graf</span>
      </div>
      <div class="qbox">Dotaz: „Kdo a kolik dluží za dodávku soli?“</div>
      <div class="abox">
        Purkmistr <b>Jan Novotný</b> převzal od <b>Solního úřadu</b> 20 beček soli za <b>250 zlatých rýnských</b>. Dluh má obec Kocourkov splatit do sv. Václava 1624
        <span class="cit mono">[ukazka_1624.jpg:ř.3–5]</span>.
      </div>
      <div class="passage">
        <div class="pt">Nalezený zdrojový blok · skóre 0.94</div>
        <div class="pb">„…od Solniho vradu prziegal dwadceti beček soli za summu 250 fl. r[enskych] kterežto penize obec Kocourkowska powinn[a] gest zaplatiti…“</div>
      </div>
    </div>
  </div>
</body></html>"""


def _render_png(html: str, out_path: Path, width: int, height: int, user_data_dir: Path) -> None:
    if not CHROME.exists():
        raise FileNotFoundError(f"Nenalezen Google Chrome na {CHROME}")
    html_file = user_data_dir / f"{out_path.stem}.html"
    html_file.write_text(html, encoding="utf-8")
    subprocess.run(
        [
            str(CHROME),
            "--headless",
            "--disable-gpu",
            f"--user-data-dir={user_data_dir / 'profile'}",
            "--force-device-scale-factor=2",
            f"--screenshot={out_path}",
            f"--window-size={width},{height}",
            html_file.as_uri(),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print(f"Written {out_path}")


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="infographics_"))
    try:
        _render_png(HERO_HTML, ASSETS / "hero.png", 1200, 675, tmp_dir)
        _render_png(STEPS_HTML, ASSETS / "jak-funguje.png", 1200, 430, tmp_dir)
        _render_png(GRAPH_RAG_HTML, ASSETS / "ukazka-graf-rag.png", 1200, 610, tmp_dir)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
