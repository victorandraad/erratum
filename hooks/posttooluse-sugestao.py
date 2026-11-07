#!/usr/bin/env python3
"""Hook PostToolUse(Bash): quando o comando falha, consulta o erratum e injeta a
correção conhecida (se houver) no contexto da sessão. Nunca bloqueia, nunca falha
a sessão se o erratum estiver fora do ar; silêncio quando não há correção confiável.

A consulta usa `find --registrar --task hook-sessao:<session_id>` para deixar rastro
na tabela `pistas` com task prefixado `hook-sessao:`, o que permite medir depois
quantas pistas vieram do hook (vs consulta manual) com uma query por prefixo de task.

Precisão antes de recall: injetar nota errada custa mais que calar (medido em 07/11/2026,
6 de 40 injeções reais estavam certas). Por isso:
1. tabela determinística para erros de shell cuja causa está no próprio texto (exit 127
   "X: command not found", "not a git repository"), sem consultar o ledger;
2. do ledger só passa achado cuja assinatura casa com uma linha significativa do erro (tokens em comum >= 3 e >= 60% da linha) e com o mesmo exit code.
Sem casamento seguro, silêncio.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys

LIMITE_DO_STDIN = 1048576
TIMEOUT_S = 1.0
TRECHO_MAX = 2000

PREFIXO = "erratum: correção conhecida para esse erro -> "
PREFIXO_TABELA = "erratum: diagnóstico direto -> "

_EXIT = re.compile(r"\AExit code (\d+)\b")
_NAO_ACHOU = re.compile(r"(?m)^(?:\S+: )?(?:line \d+: )?([^\s:]+): command not found\s*$")
_SEM_REPO = re.compile(r"(?m)^fatal: not a git repository\b")
_MARCADOR = re.compile(
    r"(?i)error|\berro\b|fatal|exception|not found|failed|falh|denied|ocupad|cannot|"
    r"unable|no such|invalid|refused|timed? ?out|\bfalse\b|nothing to commit|already"
)
_COM_DIGITO = re.compile(r"\b\w*\d\w*\b")
_PALAVRA = re.compile(r"[^\W\d_]{3,}")
# Palavras que aparecem em quase todo erro: casar só nelas não diz nada.
_GENERICAS = frozenset({
    "error", "erro", "errors", "exit", "code", "line", "file", "files", "not", "found",
    "fatal", "such", "directory", "traceback", "most", "recent", "call", "last", "the",
    "and", "for", "with", "from", "path", "stdin", "module", "warning", "failed",
    "cannot", "true", "false", "null", "none", "valor", "sha", "branch", "slug",
})
MIN_COMUNS = 3
MIN_COBERTURA = 0.6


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

    # Claude Code 2.1.x: Bash que falha dispara PostToolUseFailure e o texto vem em
    # "error" no topo, sem tool_response (payload real capturado em 28/10/2026).
    erro = dado.get("error")
    if dado.get("hook_event_name") == "PostToolUseFailure" and isinstance(erro, str) and erro.strip():
        return erro.strip()[-TRECHO_MAX:]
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
            env=env, cwd=cwd, timeout=TIMEOUT_S, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _exit_code(texto):
    m = _EXIT.match(texto or "")
    return int(m.group(1)) if m else None


def _diagnostico_direto(texto):
    codigo = _exit_code(texto)
    m = _NAO_ACHOU.search(texto)
    if m and codigo in (None, 127):
        prog = m.group(1)
        return (
            f"{PREFIXO_TABELA}`{prog}` não está instalado ou não está no PATH desta shell "
            f"(exit 127). Confira com `command -v {prog}`; instale ou use outra ferramenta."
        )
    if _SEM_REPO.search(texto):
        return (
            f"{PREFIXO_TABELA}o diretório atual não é um repositório git. Confira `pwd` e "
            "rode no repo certo (`git -C <repo> ...`)."
        )
    return None


def _tokens(texto):
    return set(_PALAVRA.findall(_COM_DIGITO.sub(" ", (texto or "").lower()))) - _GENERICAS


def _linhas_significativas(texto):
    linhas = [ln.strip() for ln in texto.splitlines() if ln.strip()]
    linhas = [ln for ln in linhas if not _EXIT.match(ln)]
    marcadas = [ln for ln in linhas if _MARCADOR.search(ln)]
    return marcadas or linhas[-1:]


def _casa(texto, achado):
    """A assinatura do achado casa com alguma linha significativa do erro?"""
    entrada = achado.get("texto") or ""
    codigo_entrada = _exit_code(entrada)
    codigo = _exit_code(texto)
    if codigo_entrada is not None and codigo is not None and codigo_entrada != codigo:
        return False
    if achado.get("origem") == "assinatura" and achado.get("veredito") == "match":
        return True
    alvo = _tokens((achado.get("assinatura") or "") + " " + entrada)
    for linha in _linhas_significativas(texto):
        tl = _tokens(linha)
        comuns = tl & alvo
        if len(comuns) >= MIN_COMUNS and len(comuns) / len(tl) >= MIN_COBERTURA:
            return True
    return False


def _nota_segura(texto, decisao):
    # O veredito do find (folga de BM25 entre o 1o e o 2o) muda quando entra erro novo no
    # ledger; o que decide aqui é o casamento da assinatura, achado a achado.
    if not isinstance(decisao, dict):
        return None
    for achado in decisao.get("achados") or []:
        if achado.get("origem") not in ("fts", "assinatura") or not _casa(texto, achado):
            continue
        for correcao in achado.get("correcoes") or []:
            if correcao.get("nota"):
                return correcao["nota"]
    return None


def sugestao(texto, consultar):
    """Texto a injetar para esse erro, ou None. `consultar()` devolve o find --json."""
    direto = _diagnostico_direto(texto)
    if direto:
        return direto
    nota = _nota_segura(texto, consultar())
    return f"{PREFIXO}{nota}" if nota else None


def _decisao_do_find(texto, dado):
    resultado = _consultar(texto, dado)
    if resultado is None or resultado.returncode not in (0, 1) or not resultado.stdout:
        return None
    try:
        return json.loads(resultado.stdout)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def main():
    dado = _payload()
    if dado is None or dado.get("tool_name") != "Bash":
        return 0
    texto = _texto_do_erro(dado)
    if not texto:
        return 0
    contexto = sugestao(texto, lambda: _decisao_do_find(texto, dado))
    if not contexto:
        return 0
    saida = {
        "hookSpecificOutput": {
            "hookEventName": dado.get("hook_event_name") or "PostToolUse",
            "additionalContext": contexto,
        }
    }
    sys.stdout.write(json.dumps(saida, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
