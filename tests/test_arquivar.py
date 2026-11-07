"""`erratum arquivar --antes DATA`: marca ocorrências antigas como arquivadas, sem apagar.

Ocorrência é o que aconteceu (errors, pistas, gate_runs, wins, usos_de_receita). Conhecimento
(fixes, receitas) não arquiva: continua casando erro novo.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from tests.apoio import CasoComLedger


class TestArquivar(CasoComLedger):
    def setUp(self):
        super().setUp()
        self.relogio.agora = datetime(2026, 10, 1, tzinfo=timezone.utc)
        self.ledger.registrar_erro("disco cheio em /var/dados velho", "acme")
        self.ledger.registrar_erro("falha de rede antiga xyz", "acme")
        self.ledger.registrar_erro("falha de rede antiga xyz", "outro")
        self.ledger.registrar_correcao(
            "disco cheio em /var/dados velho", "rotacione o log do disco", "acme")
        self.ledger.registrar_portao("pint", "reprovou", "", "acme")
        self.relogio.agora = datetime(2026, 11, 10, tzinfo=timezone.utc)
        self.ledger.registrar_erro("timeout recente no deploy", "acme")

    def _contar(self, tabela, arquivadas):
        cond = "IS NOT NULL" if arquivadas else "IS NULL"
        return self.banco.consultar(
            f"SELECT COUNT(*) AS n FROM {tabela} WHERE arquivado_em {cond}")[0]["n"]

    def test_dry_run_conta_sem_marcar(self):
        codigo, saida = self.cli("arquivar", "--antes", "2026-11-07", "--all-projects",
                                 "--dry-run", "--json")
        self.assertEqual(codigo, 0)
        dado = json.loads(saida)
        self.assertEqual(dado["por_projeto"]["acme"]["errors"], 2)
        self.assertEqual(dado["por_projeto"]["outro"]["errors"], 1)
        self.assertTrue(dado["dry_run"])
        self.assertEqual(self._contar("errors", True), 0)

    def test_marca_so_antes_do_corte_e_do_projeto(self):
        codigo, saida = self.cli("arquivar", "--antes", "2026-11-07", "--project", "acme",
                                 "--json")
        self.assertEqual(codigo, 0)
        dado = json.loads(saida)
        self.assertEqual(dado["por_projeto"],
                         {"acme": {"errors": 2, "pistas": 2, "gate_runs": 1}})
        self.assertEqual(self._contar("errors", True), 2)
        self.assertEqual(self._contar("errors", False), 2)  # outro + recente
        n = self.banco.consultar("SELECT COUNT(*) AS n FROM fixes")[0]["n"]
        self.assertEqual(n, 1)

    def test_idempotente_e_nao_apaga(self):
        self.cli("arquivar", "--antes", "2026-11-07", "--all-projects")
        _, saida = self.cli("arquivar", "--antes", "2026-11-07", "--all-projects", "--json")
        self.assertEqual(json.loads(saida)["total"], 0)
        n = self.banco.consultar("SELECT COUNT(*) AS n FROM errors")[0]["n"]
        self.assertEqual(n, 4)

    def test_data_invalida_sai_com_erro(self):
        codigo, _ = self.cli("arquivar", "--antes", "07/11/2026", "--all-projects")
        self.assertEqual(codigo, 2)

    def test_top_ignora_arquivadas_salvo_flag(self):
        self.cli("arquivar", "--antes", "2026-11-07", "--all-projects")
        _, saida = self.cli("top", "--all-projects", "--json")
        assinaturas = [p["assinatura"] for p in json.loads(saida)["padroes"]]
        self.assertEqual(assinaturas, ["timeout recente no deploy"])
        self.assertEqual(json.loads(saida)["portoes"], [])
        _, saida = self.cli("top", "--all-projects", "--json", "--incluir-arquivadas")
        assinaturas = [p["assinatura"] for p in json.loads(saida)["padroes"]]
        self.assertIn("falha de rede antiga xyz", assinaturas)

    def test_find_ignora_ocorrencia_arquivada_sem_correcao(self):
        self.cli("arquivar", "--antes", "2026-11-07", "--all-projects")
        _, saida = self.cli("find", "falha de rede antiga xyz", "--json")
        self.assertEqual(json.loads(saida)["veredito"], "abstain")
        _, saida = self.cli("find", "falha de rede antiga xyz", "--json",
                            "--incluir-arquivadas")
        self.assertNotEqual(json.loads(saida)["veredito"], "abstain")

    def test_find_mantem_correcao_de_ocorrencia_arquivada(self):
        self.cli("arquivar", "--antes", "2026-11-07", "--all-projects")
        _, saida = self.cli("find", "disco cheio em /var/dados velho", "--json")
        notas = [c["nota"] for a in json.loads(saida)["achados"] for c in a["correcoes"]]
        self.assertIn("rotacione o log do disco", notas)

    def test_efeito_ignora_pistas_arquivadas(self):
        self.ledger.registrar_pistas_de_consulta("disco cheio em /var/dados velho", "acme",
                                                 task="t1")
        self.banco.consultar("UPDATE pistas SET ts = '2026-10-02T00:00:00+00:00'")
        self.cli("arquivar", "--antes", "2026-11-07", "--all-projects")
        _, saida = self.cli("efeito", "--all-projects", "--json")
        self.assertEqual(json.loads(saida)["tasks"][2]["n"], 0)
        _, saida = self.cli("efeito", "--all-projects", "--json", "--incluir-arquivadas")
        self.assertEqual(json.loads(saida)["tasks"][2]["n"], 1)

    def test_desarquivar_volta_tudo(self):
        self.cli("arquivar", "--antes", "2026-11-07", "--all-projects")
        codigo, _ = self.cli("arquivar", "--desfazer", "--antes", "2026-11-07",
                             "--all-projects")
        self.assertEqual(codigo, 0)
        self.assertEqual(self._contar("errors", True), 0)
