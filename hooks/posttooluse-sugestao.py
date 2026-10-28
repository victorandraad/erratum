#!/usr/bin/env python3
"""Hook PostToolUse(Bash): quando o comando falha, consulta o erratum e injeta a
correção conhecida (se houver) no contexto da sessão. Nunca bloqueia, nunca falha
a sessão se o erratum estiver fora do ar; silêncio quando não há correção confiável.

A consulta usa `find --registrar --task hook-sessao:<session_id>` para deixar rastro
na tabela `pistas` com task prefixado `hook-sessao:`, o que permite medir depois
quantas pistas vieram do hook (vs consulta manual) com uma query por prefixo de task.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

LIMITE_DO_STDIN = 1048576
TIMEOUT_S = 1.0
TRECHO_MAX = 2000


def _payload():
    try:
        bruto = sys.stdin.read(LIMITE_DO_STDIN + 1)
    except OSError:
        return None
    if len(bruto) > LIMITE_DO_STDIN or not (bruto or "").strip():
        return None
    try:
        dado = json.loads(bruto)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return dado if isinstance(dado, dict) else None


def _texto_do_erro(dado):
    # Caminho atual (PostToolUse): tool_response.is_error + stderr/output/stdout.
    resp = dado.get("tool_response")
    if isinstance(resp, dict) and resp.get("is_error"):
        for campo in ("stderr", "output", "stdout"):
            v = resp.get(campo)
            if isinstance(v, str) and v.strip():
                return v.strip()[-TRECHO_MAX:]

    # Claude Code 2.1.x: Bash que falha dispara PostToolUseFailure, sem
    # tool_response.is_error nunca vindo True. O payload documentado traz
    # "is_error": true e "hook_event_name": "PostToolUseFailure" no nível
    # raiz (doc oficial de hooks); hook_event_name sozinho já basta como
    # sinal, caso alguma build não preencha o is_error de topo.
    falhou = dado.get("hook_event_name") == "PostToolUseFailure" or dado.get("is_error")
    if falhou and isinstance(resp, dict):
        conteudo = resp.get("content")
        if isinstance(conteudo, list):
            partes = [
                bloco.get("text") for bloco in conteudo
                if isinstance(bloco, dict) and isinstance(bloco.get("text"), str)
            ]
            texto = "\n".join(p for p in partes if p.strip())
            if texto.strip():
                return texto.strip()[-TRECHO_MAX:]
    return None


def _consultar(texto, dado):
    python = os.environ.get("ERRATUM_PYTHON") or sys.executable
    raiz = os.environ.get("ERRATUM_HOME", "/root/erratum")
    env = dict(os.environ)
    env["PYTHONPATH"] = raiz + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    session = dado.get("session_id") or "desconhecida"
    argv = [
        python, "-m", "erratum", "find", "-", "-n", "3", "--json",
        "--registrar", "--task", f"hook-sessao:{session}",
    ]
    cwd = dado.get("cwd")
    if not (isinstance(cwd, str) and os.path.isdir(cwd)):
        cwd = None
    try:
        return subprocess.run(
            argv, input=texto, capture_output=True, text=True,
            env=env, cwd=cwd, timeout=TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _pista_confiavel(saida_json):
    try:
        decisao = json.loads(saida_json.stdout)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if decisao.get("veredito") != "match":
        return None
    for achado in decisao.get("achados") or []:
        correcoes = achado.get("correcoes") or []
        if correcoes:
            nota = correcoes[0].get("nota")
            if nota:
                return nota
    return None


def main():
    dado = _payload()
    if dado is None or dado.get("tool_name") != "Bash":
        return 0
    texto = _texto_do_erro(dado)
    if not texto:
        return 0
    resultado = _consultar(texto, dado)
    if resultado is None or resultado.returncode not in (0, 1) or not resultado.stdout:
        return 0
    nota = _pista_confiavel(resultado)
    if not nota:
        return 0
    saida = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": f"erratum: correção conhecida para esse erro -> {nota}",
        }
    }
    sys.stdout.write(json.dumps(saida, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
