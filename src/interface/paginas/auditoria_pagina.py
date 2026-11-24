"""Auditoria: eventos com filtro e a verificação da cadeia de hashes."""

import json

import pandas as pd
import streamlit as st

import servicos
from interface import comum


def render() -> None:
    comum.titulo(
        "Auditoria",
        "Log append-only com cadeia de hashes SHA-256. Ele nunca guarda conteúdo das "
        "reuniões: só ids, contagens, status, nomes de arquivo e e-mails mascarados.",
    )
    colunas = st.columns([2, 1])
    evento = colunas[0].selectbox("Evento", [""] + comum.ler("eventos_de_auditoria"),
                                  format_func=lambda e: e or "Todos")
    limite = colunas[1].number_input("Quantos mostrar", min_value=10, max_value=1000, value=100, step=10)
    registros = comum.ler("listar_auditoria", evento or None, int(limite))
    if registros:
        st.dataframe(
            pd.DataFrame(
                [
                    {"Nº": r.id, "Quando (UTC)": r.criado_em.replace("T", " ")[:19], "Evento": r.evento,
                     "Entidade": r.entidade or "", "Id": r.entidade_id,
                     "Detalhes": json.dumps(r.detalhes, ensure_ascii=False, sort_keys=True)}
                    for r in registros
                ]
            ),
            hide_index=True, width="stretch",
        )
    else:
        st.info("Nenhum evento registrado.")

    st.subheader("Integridade")
    if st.button("🔐 Verificar integridade", type="primary"):
        resultado = servicos.verificar_auditoria()
        if not resultado.integra:
            st.error(f"Cadeia adulterada a partir do registro #{resultado.primeira_invalida}: {resultado.motivo}.")
        elif resultado.total == 0:
            st.success("Nenhum registro ainda: nada a verificar.")
        else:
            st.success(f"Cadeia íntegra: {resultado.total} registro(s) conferido(s).")
            st.code(resultado.ultimo_hash, language=None)
            st.warning(
                "Guarde este último hash **fora desta máquina** (anotação, e-mail para você): sem "
                "uma âncora externa, quem tem acesso ao arquivo pode reescrever a cadeia inteira."
            )
