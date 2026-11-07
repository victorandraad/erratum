"""Precisão do hook PostToolUse medida em 40 injeções reais (tests/fixtures/hook_amostra40.json).

Cada caso traz o erro reconstruído, a nota que o hook injetou antes, se ela resolvia o erro
(`antes_correta`), o que deveria sair (`esperado`, substring) e a resposta do `find --json`
capturada do ledger. O teste roda a decisão pura do hook sobre essa resposta, sem banco.
"""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
HOOK = RAIZ / "hooks" / "posttooluse-sugestao.py"
AMOSTRA = Path(__file__).resolve().parent / "fixtures" / "hook_amostra40.json"


def _carregar_hook():
    spec = importlib.util.spec_from_file_location("posttooluse_sugestao", HOOK)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    return modulo


def _medir(casos, decidir):
    injetados = corretos = 0
    for caso in casos:
        saida = decidir(caso)
        if saida is None:
            continue
        injetados += 1
        if caso["esperado"] and caso["esperado"] in saida:
            corretos += 1
    return injetados, corretos


class TestePrecisaoHook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.hook = _carregar_hook()
        cls.casos = json.loads(AMOSTRA.read_text(encoding="utf-8"))

    def _decidir(self, caso):
        return self.hook.sugestao(caso["erro"], lambda: caso["find"])

    def test_amostra_tem_40_casos_rotulados(self):
        self.assertEqual(len(self.casos), 40)
        antes = sum(1 for c in self.casos if c["antes_correta"])
        self.assertLess(antes / 40, 0.5)

    def test_precisao_na_amostra_real_chega_a_90_porcento(self):
        injetados, corretos = _medir(self.casos, self._decidir)
        self.assertGreater(injetados, 0)
        self.assertGreaterEqual(corretos / injetados, 0.9, (corretos, injetados))

    def test_mantem_as_correcoes_verdadeiras_do_ledger(self):
        for caso in self.casos:
            if not caso["antes_correta"]:
                continue
            with self.subTest(caso=caso["caso"]):
                saida = self._decidir(caso)
                self.assertIsNotNone(saida)
                self.assertIn(caso["esperado"], saida)

    def test_command_not_found_127_vem_da_tabela_sem_consultar_o_ledger(self):
        def nao_consulta():
            raise AssertionError("não devia consultar o ledger")

        erro = "Exit code 127\n/bin/bash: line 1: sqlite3: command not found"
        saida = self.hook.sugestao(erro, nao_consulta)
        self.assertIn("`sqlite3` não está instalado", saida)
        self.assertNotIn("Environment=", saida)

    def test_command_not_found_fora_do_127_nao_usa_a_tabela(self):
        erro = "Exit code 2\n/bin/bash: line 103: secret_file: command not found"
        self.assertIsNone(self.hook.sugestao(erro, lambda: {"veredito": "abstain"}))

    def test_nota_de_achado_que_nao_casa_nao_e_injetada(self):
        decisao = {"veredito": "match", "achados": [
            {"origem": "fts", "veredito": "match", "assinatura": "x y z", "texto": "",
             "correcoes": []},
            {"origem": "fts", "veredito": "talvez", "assinatura": "outra", "texto": "",
             "correcoes": [{"nota": "Defina o PATH completo"}]},
        ]}
        erro = "Exit code 1\nfatal: 'main' is already used by worktree at '/home/u/x'"
        self.assertIsNone(self.hook.sugestao(erro, lambda: decisao))

    def test_assinatura_que_nao_casa_com_o_erro_nao_passa(self):
        decisao = {"veredito": "match", "achados": [
            {"origem": "fts", "veredito": "match",
             "assinatura": "exit code n /PATH line n: vendor/PATH no such file or directory",
             "texto": "", "correcoes": [{"nota": "worktree agora vem com vendor"}]},
        ]}
        erro = ('Exit code 1\nTraceback (most recent call last):\n  File "<stdin>", line 6\n'
                "AttributeError: 'float' object has no attribute 'strip'")
        self.assertIsNone(self.hook.sugestao(erro, lambda: decisao))

    def test_exit_code_diferente_do_registrado_nao_passa(self):
        decisao = {"veredito": "match", "achados": [
            {"origem": "fts", "veredito": "match", "assinatura": "lock ocupado",
             "texto": "Exit code 3\nerro: lock ocupado na aba, tente de novo",
             "correcoes": [{"nota": "leia o PID"}]},
        ]}
        erro = "Exit code 1\nerro: lock ocupado na aba, tente de novo"
        self.assertIsNone(self.hook.sugestao(erro, lambda: decisao))


if __name__ == "__main__":
    unittest.main()
