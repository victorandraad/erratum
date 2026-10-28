"""Hook PostToolUse (hooks/posttooluse-sugestao.py): quando o Bash falha, consulta o
erratum e injeta a correção conhecida via additionalContext. Sem correção, silêncio.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
HOOK = RAIZ / "hooks" / "posttooluse-sugestao.py"


class TesteHookPostToolUse(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = str(Path(self._tmp.name) / "ledger.db")
        self.ambiente = dict(os.environ)
        self.ambiente["ERRATUM_DB"] = self.db
        self.ambiente["ERRATUM_HOME"] = str(RAIZ)
        self.ambiente["PYTHONPATH"] = str(RAIZ)
        self.ambiente["PYTHONDONTWRITEBYTECODE"] = "1"

    def _rodar(self, payload):
        return subprocess.run(
            [sys.executable, str(HOOK)],
            input=json.dumps(payload),
            env=self.ambiente, capture_output=True, text=True, timeout=10,
        )

    def _payload(self, texto_erro):
        return {
            "tool_name": "Bash",
            "session_id": "sess-1",
            "cwd": str(RAIZ),
            "tool_response": {"is_error": True, "stderr": texto_erro},
        }

    def test_sem_correcao_conhecida_fica_em_silencio(self):
        r = self._rodar(self._payload("erro nunca visto antes xyzxyz123"))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_tool_ok_nao_consulta(self):
        payload = self._payload("ignorado")
        payload["tool_response"]["is_error"] = False
        r = self._rodar(payload)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")

    def test_correcao_conhecida_vira_additional_context(self):
        erro = "ModuleNotFoundError: No module named 'foo_bar_teste'"
        subprocess.run(
            [sys.executable, "-m", "erratum", "err", erro, "--project", "geral",
             "--stage", "dev", "--tool", "Bash"],
            env=self.ambiente, check=True, capture_output=True,
        )
        subprocess.run(
            [sys.executable, "-m", "erratum", "fix", erro,
             "instale a dependência que falta: pip install foo_bar_teste",
             "--project", "geral"],
            env=self.ambiente, check=True, capture_output=True,
        )
        r = self._rodar(self._payload(erro))
        self.assertEqual(r.returncode, 0)
        saida = json.loads(r.stdout)
        contexto = saida["hookSpecificOutput"]["additionalContext"]
        self.assertIn("pip install foo_bar_teste", contexto)

    def _payload_post_tool_use_failure(self, texto_erro):
        # Claude Code 2.1.x: Bash que falha dispara PostToolUseFailure, sem
        # tool_response.is_error. O erro vem em tool_response.content[].text
        # (ou no campo "error" de alto nivel).
        return {
            "hook_event_name": "PostToolUseFailure",
            "tool_name": "Bash",
            "session_id": "sess-1",
            "cwd": str(RAIZ),
            "error": "Command failed with exit code 1",
            "is_error": True,
            "tool_response": {
                "type": "tool_result",
                "content": [{"type": "text", "text": texto_erro}],
                "is_error": True,
            },
        }

    def test_post_tool_use_failure_sem_is_error_de_topo_tambem_funciona(self):
        # Nem toda build do Claude Code preenche is_error no nivel raiz do
        # payload (so documentado no exemplo oficial); hook_event_name sozinho
        # já deve bastar como sinal de falha.
        erro = "ModuleNotFoundError: No module named 'foo_bar_teste3'"
        subprocess.run(
            [sys.executable, "-m", "erratum", "err", erro, "--project", "geral",
             "--stage", "dev", "--tool", "Bash"],
            env=self.ambiente, check=True, capture_output=True,
        )
        subprocess.run(
            [sys.executable, "-m", "erratum", "fix", erro,
             "instale a dependência que falta: pip install foo_bar_teste3",
             "--project", "geral"],
            env=self.ambiente, check=True, capture_output=True,
        )
        payload = self._payload_post_tool_use_failure(erro)
        del payload["is_error"]
        r = self._rodar(payload)
        self.assertEqual(r.returncode, 0)
        saida = json.loads(r.stdout)
        contexto = saida["hookSpecificOutput"]["additionalContext"]
        self.assertIn("pip install foo_bar_teste3", contexto)

    def test_post_tool_use_failure_vira_additional_context(self):
        erro = "ModuleNotFoundError: No module named 'foo_bar_teste2'"
        subprocess.run(
            [sys.executable, "-m", "erratum", "err", erro, "--project", "geral",
             "--stage", "dev", "--tool", "Bash"],
            env=self.ambiente, check=True, capture_output=True,
        )
        subprocess.run(
            [sys.executable, "-m", "erratum", "fix", erro,
             "instale a dependência que falta: pip install foo_bar_teste2",
             "--project", "geral"],
            env=self.ambiente, check=True, capture_output=True,
        )
        r = self._rodar(self._payload_post_tool_use_failure(erro))
        self.assertEqual(r.returncode, 0)
        saida = json.loads(r.stdout)
        contexto = saida["hookSpecificOutput"]["additionalContext"]
        self.assertIn("pip install foo_bar_teste2", contexto)

    def test_payload_real_post_tool_use_failure_registra_pista(self):
        # Capturado do Claude Code em 28/10/2026: erro vem em "error" no topo, sem tool_response.
        payload = {
            "session_id": "sess-real", "cwd": str(RAIZ),
            "hook_event_name": "PostToolUseFailure", "tool_name": "Bash",
            "tool_input": {"command": "ls ./nao-existe"},
            "error": "Exit code 2\nls: cannot access './nao-existe': No such file or directory",
            "is_interrupt": False,
        }
        self.assertEqual(self._rodar(payload).returncode, 0)
        import sqlite3
        linhas = sqlite3.connect(self.db).execute(
            "select task from pistas where task = 'hook-sessao:sess-real'"
        ).fetchall()
        self.assertTrue(linhas)

    def test_pista_registrada_com_task_hook_sessao(self):
        erro = "erro qualquer registrado so pra contar pista"
        self._rodar(self._payload(erro))
        import sqlite3
        con = sqlite3.connect(self.db)
        linhas = con.execute(
            "select task from pistas where task like 'hook-sessao:%'"
        ).fetchall()
        self.assertTrue(any(l[0] == "hook-sessao:sess-1" for l in linhas))


if __name__ == "__main__":
    unittest.main()
