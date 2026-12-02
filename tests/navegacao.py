"""Navegação dos testes de interface: o menu principal (3 páginas) e o bloco
"⚙️ Configurações" (3 páginas avançadas) são dois grupos de opções."""

from streamlit.testing.v1 import AppTest


def paginas(at: AppTest) -> list[str]:
    """Todas as telas do menu, principais e avançadas, na ordem do menu."""
    return [opcao for menu in at.sidebar.radio for opcao in menu.options]


def ir(at: AppTest, pagina: str) -> AppTest:
    menu = next(m for m in at.sidebar.radio if pagina in m.options)
    menu.set_value(pagina).run()
    return at
