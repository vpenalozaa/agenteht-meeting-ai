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

# (rótulo no menu, nome do arquivo, texto que indica a página pronta, em "Configurações"?)
PAGINAS = [
    ("🎙️ Nova ata", "nova_ata", "Reunião de exemplo", False),
    ("🎙️ Nova ata", "nova_ata_resultado", "Reunião de exemplo", False),  # passo 3, com o exemplo
    ("📚 Minhas atas", "minhas_atas", "Abrir a ata", False),
    ("✅ Tarefas", "tarefas", "Quadro", False),
    ("🧾 Auditoria", "auditoria", "Integridade", True),
    ("🛡️ Governança e privacidade", "governanca", "Como o produto trata os dados", True),
    ("📬 Follow-up (simulação)", "followup", "Simular follow-up", True),
]
LARGURA = 1440
LARGURA_CELULAR = 390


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
                for rotulo, nome, pronto, avancada in PAGINAS:
                    pagina.set_viewport_size({"width": LARGURA, "height": 900})
                    lateral = pagina.get_by_test_id("stSidebar")
                    if avancada and not lateral.get_by_text(rotulo, exact=True).is_visible():
                        lateral.get_by_text("⚙️ Configurações").click()  # abre o bloco recolhido
                    if nome == "nova_ata":  # volta ao passo 1
                        lateral.get_by_text("📚 Minhas atas", exact=True).click()
                        pagina.wait_for_timeout(800)
                    lateral.get_by_text(rotulo, exact=True).click()
                    _esperar_pagina(pagina, pronto)
                    if nome == "auditoria":  # mostra o selo de integridade
                        pagina.get_by_role("button", name="Verificar integridade").click()
                        pagina.get_by_text("Guarde este último hash").first.wait_for(timeout=60_000)
                    if nome == "nova_ata_resultado":  # mostra a ata de exemplo (a demo não tem upload)
                        pagina.get_by_role("button", name="Usar reunião de exemplo").click()
                        pagina.get_by_text("Ata de exemplo pronta").first.wait_for(timeout=60_000)
                        _esperar_pagina(pagina, "Ata de exemplo pronta")
                    pagina.set_viewport_size({"width": LARGURA, "height": min(_altura_total(pagina) + 40, 6000)})
                    pagina.wait_for_timeout(1500)
                    sufixo = "_claro" if claro else ""
                    arquivo = saida / f"interface_{nome}{sufixo}.png"
                    pagina.screenshot(path=str(arquivo), full_page=True)
                    arquivos.append(arquivo)
                # Celular: a ata de exemplo pronta numa tela estreita (menu recolhido).
                celular = navegador.new_page(viewport={"width": LARGURA_CELULAR, "height": 844},
                                             color_scheme="light" if claro else "dark", device_scale_factor=1)
                celular.goto(url, wait_until="networkidle")
                celular.get_by_text(demo.FAIXA.split(".")[0], exact=False).first.wait_for(timeout=60_000)
                celular.get_by_role("button", name="Usar reunião de exemplo").click()
                _esperar_pagina(celular, "Ata de exemplo pronta")
                arquivo = saida / f"interface_celular{'_claro' if claro else ''}.png"
                celular.screenshot(path=str(arquivo), full_page=True)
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
