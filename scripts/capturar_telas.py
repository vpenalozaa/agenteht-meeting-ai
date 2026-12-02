"""Gera as capturas de tela da interface (modo demonstração) em docs/img/.

    python scripts/capturar_telas.py            # tema escuro
    python scripts/capturar_telas.py --claro    # tema claro

Ferramenta de desenvolvimento: precisa do Playwright (requirements-dev.txt),
que não faz parte do requirements.txt de produção:

    pip install -r requirements-dev.txt
    python -m playwright install chromium

O que ele faz, sem tocar em dados reais:
- gera um banco de demonstração numa pasta temporária (dados fictícios);
- sobe a interface em 127.0.0.1 com AGENTEHT_DEMO=1, o que bloqueia
  qualquer chamada externa do app;
- força vazias as variáveis do .env.example, para a página de configuração
  não refletir a sua configuração real;
- fotografa cada página e encerra o servidor.
"""

import argparse
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

# Rótulo no menu → (nome do arquivo, texto que indica a página pronta).
PAGINAS = {
    "📊 Painel": ("painel", "Atividade recente"),
    "🎙️ Nova reunião": ("nova_reuniao", "Reunião de exemplo"),
    "📋 Atas": ("atas", "Abrir a ata"),
    "✅ Tarefas": ("tarefas", "Follow-up das tarefas vencidas"),
    "🧾 Auditoria": ("auditoria", "Integridade"),
    "⚙️ Configuração e governança": ("configuracao", "Como o produto trata os dados"),
}
LARGURA = 1440


def _esperar_pagina(pagina, texto: str) -> None:
    """Espera o texto da página, o fim da execução do script e dos esqueletos."""
    pagina.get_by_text(texto, exact=False).first.wait_for(timeout=60_000)
    pagina.wait_for_function(
        "() => !document.querySelector('[data-testid=\"stSkeleton\"]') && "
        "!document.querySelector('[data-testid=\"stStatusWidget\"] [data-testid=\"stStatusWidgetRunningIcon\"]')",
        timeout=60_000,
    )
    pagina.wait_for_timeout(2500)  # gráficos (Vega) e fontes


def _altura_total(pagina) -> int:
    """O Streamlit rola um contêiner interno: mede a altura real do conteúdo."""
    return pagina.evaluate(
        "() => Math.max(document.querySelector('[data-testid=\"stMain\"]')?.scrollHeight || 0, "
        "document.body.scrollHeight)"
    )


def _porta_livre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _variaveis_do_exemplo() -> list[str]:
    """Só os NOMES das variáveis do .env.example (nunca valores do .env)."""
    texto = (RAIZ / ".env.example").read_text(encoding="utf-8")
    return re.findall(r"^([A-Z][A-Z0-9_]*)=", texto, re.M)


def _esperar(url: str, limite: float = 90) -> None:
    import urllib.request

    fim = time.time() + limite
    while time.time() < fim:
        try:
            with urllib.request.urlopen(f"{url}/_stcore/health", timeout=2) as resposta:
                if resposta.status == 200:
                    return
        except OSError:
            time.sleep(0.5)
    raise RuntimeError("A interface não respondeu a tempo.")


def capturar(claro: bool = False, saida: Path = RAIZ / "docs" / "img") -> list[Path]:
    from playwright.sync_api import sync_playwright

    import demo

    saida.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as pasta:
        banco = Path(pasta) / "demo" / "demo.db"
        demo.gerar(banco)
        porta = _porta_livre()
        ambiente = {**os.environ, **{nome: "" for nome in _variaveis_do_exemplo()},
                    "AGENTEHT_DEMO": "1", "AGENTEHT_DEMO_DB": str(banco)}
        servidor = subprocess.Popen(
            [sys.executable, "-m", "streamlit", "run", str(RAIZ / "src" / "interface" / "app.py"),
             "--server.address", "127.0.0.1", "--server.port", str(porta), "--server.headless", "true",
             "--browser.gatherUsageStats", "false"],
            cwd=RAIZ, env=ambiente, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        arquivos = []
        try:
            url = f"http://127.0.0.1:{porta}"
            _esperar(url)
            with sync_playwright() as p:
                navegador = p.chromium.launch()
                pagina = navegador.new_page(viewport={"width": LARGURA, "height": 900},
                                            color_scheme="light" if claro else "dark",
                                            device_scale_factor=1)
                pagina.goto(url, wait_until="networkidle")
                # A faixa atual da demonstração (demo.FAIXA), no topo de todas as páginas.
                pagina.get_by_text(demo.FAIXA.split(".")[0], exact=False).first.wait_for(timeout=60_000)
                for rotulo, (nome, pronto) in PAGINAS.items():
                    pagina.set_viewport_size({"width": LARGURA, "height": 900})
                    pagina.get_by_test_id("stSidebar").get_by_text(rotulo, exact=True).click()
                    _esperar_pagina(pagina, pronto)
                    if nome == "auditoria":  # mostra o selo de integridade
                        pagina.get_by_role("button", name="Verificar integridade").click()
                        pagina.get_by_text("Guarde este último hash").first.wait_for(timeout=60_000)
                    if nome == "nova_reuniao":  # mostra a ata de exemplo (a demo não tem upload)
                        pagina.get_by_role("button", name="Ver resultado de exemplo").click()
                        pagina.get_by_text("Ata de exemplo pronta").first.wait_for(timeout=60_000)
                        _esperar_pagina(pagina, "Ata de exemplo pronta")
                    pagina.set_viewport_size({"width": LARGURA, "height": min(_altura_total(pagina) + 40, 6000)})
                    pagina.wait_for_timeout(1500)
                    sufixo = "_claro" if claro else ""
                    arquivo = saida / f"interface_{nome}{sufixo}.png"
                    pagina.screenshot(path=str(arquivo), full_page=True)
                    arquivos.append(arquivo)
                navegador.close()
        finally:
            servidor.terminate()
            try:
                servidor.wait(timeout=15)
            except subprocess.TimeoutExpired:
                servidor.kill()
    return arquivos


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Capturas de tela da interface (modo demonstração).")
    parser.add_argument("--claro", action="store_true", help="tema claro (padrão: escuro)")
    args = parser.parse_args()
    for arquivo in capturar(claro=args.claro):
        print(f"🖼️  {arquivo.relative_to(RAIZ)}")
