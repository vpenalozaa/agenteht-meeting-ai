"""Auditoria: tabela legível, hashes em fonte mono e a verificação da cadeia."""

import json

import pandas as pd
import streamlit as st

import servicos
from interface import comum, tema


def _curto(valor: str, tamanho: int = 12) -> str:
    return f"{valor[:tamanho]}…" if valor and len(valor) > tamanho else (valor or "")


def render() -> None:
    comum.titulo(
        "Auditoria",
        "Registro de tudo o que foi feito, à prova de alteração (cadeia de hashes SHA-256). "
        "Nunca guarda o conteúdo das reuniões: só ids, contagens, status, nomes de arquivo e e-mails mascarados.",
    )
    with st.container(border=True):
        colunas = st.columns([2, 1], vertical_alignment="bottom")
        evento = colunas[0].selectbox(
            "Evento", [""] + comum.ler("eventos_de_auditoria"),
            format_func=lambda e: "Todos" if not e else f"{tema.icone_evento(e)} {e}",
        )
        limite = colunas[1].number_input("Quantos mostrar", min_value=10, max_value=1000, value=100, step=10)
    registros = comum.ler("listar_auditoria", evento or None, int(limite))

    if not registros:
        comum.vazio("Nenhum evento registrado", "Os eventos aparecem quando atas são geradas, revisadas ou excluídas.", "🧾")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {"Nº": r.id, "Quando (UTC)": r.criado_em.replace("T", " ")[:19],
                     "Evento": f"{tema.icone_evento(r.evento)} {r.evento}",
                     "Entidade": r.entidade or "", "Id": r.entidade_id,
                     "Hash": _curto(r.hash),
                     "Detalhes": json.dumps(r.detalhes, ensure_ascii=False, sort_keys=True)}
                    for r in registros
                ]
            ),
            hide_index=True, width="stretch",
            column_config={"Hash": st.column_config.TextColumn("Hash", help="Início do hash; veja o completo abaixo.")},
        )
        with st.expander("🔎 Ver o hash completo de um registro"):
            escolhido = st.selectbox("Registro", [r.id for r in registros], format_func=lambda i: f"#{i}")
            registro = next(r for r in registros if r.id == escolhido)
            comum.mostrar(
                f'<div class="ah-cartao"><div class="ah-kpi-rotulo">hash_anterior</div>{tema.codigo(registro.hash_anterior)}'
                f'<div class="ah-kpi-rotulo" style="margin-top:.6rem">hash</div>{tema.codigo(registro.hash)}</div>'
            )

    comum.secao("Integridade", "Recalcula a cadeia inteira e aponta o primeiro registro adulterado.", "🔐")
    if st.button("🔐 Verificar integridade", type="primary"):
        with st.spinner("Recalculando a cadeia de hashes…"):
            resultado = servicos.verificar_auditoria()
        comum.mostrar(tema.selo_integridade(resultado.integra, resultado.total, resultado.motivo,
                                            resultado.primeira_invalida))
        if resultado.integra and resultado.total:
            st.caption("Último hash:")
            st.code(resultado.ultimo_hash, language=None)
            st.warning(
                "Guarde este último hash **fora desta máquina** (anotação, e-mail para você): sem "
                "uma âncora externa, quem tem acesso ao arquivo pode reescrever a cadeia inteira.",
                icon="📌",
            )
        elif not resultado.integra:
            st.error(
                f"Cadeia adulterada a partir do registro #{resultado.primeira_invalida}: {resultado.motivo}.",
                icon="🚨",
            )
