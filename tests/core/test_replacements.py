"""
候选、筛选、行情与终端逐一替换，其余能力及核心保持相同。
"""

import unittest
from dataclasses import replace
from decimal import Decimal

from contracts.core import OperationRequest, TaskStatus
from contracts.lifecycle import ExecutionMode
from core.application import Application
from core.workflow import Workflow
from tests.fakes.alternatives import PublishedCandidates, PublishedMarket, PublishedTerminal, ThresholdScreening
from tests.fakes.scenario import Scenario


class ReplacementTests(unittest.TestCase):
    def test_each_independent_implementation_completes_same_contract_flow(self) -> None:
        for replacement in ("candidates", "screening", "market", "terminal"):
            with self.subTest(replacement=replacement):
                scenario = Scenario()
                candidates = scenario.candidates
                screening = scenario.screening
                market = scenario.market
                terminal = scenario.terminal
                if replacement == "candidates":
                    candidates = PublishedCandidates(replace(scenario.candidates.batch, batch_id="published-batch"))
                elif replacement == "screening":
                    screening = ThresholdScreening()
                elif replacement == "market":
                    value = scenario.market.snapshot(scenario.security, scenario.clock.now().date())
                    market = PublishedMarket(
                        replace(value, evidence=(replace(value.evidence[0], source_id="published"),))
                    )
                else:
                    terminal = PublishedTerminal(
                        scenario.terminal.account(scenario.clock.now().date()), scenario.terminal.result
                    )
                workflow = Workflow(
                    scenario.storage,
                    scenario.clock,
                    candidates,
                    screening,
                    market,
                    scenario.rules,
                    scenario.buying,
                    scenario.portfolio,
                    terminal,
                    scenario.acceptance,
                    rule_inputs=scenario.rule_inputs,
                    mode=ExecutionMode.SIMULATION,
                    send_gate=scenario.send_gate,
                )
                application = Application(scenario.storage, scenario.clock, workflow)
                application.submit(OperationRequest("request-1", "pool-1"))
                application.run_next()
                self.assertEqual(len(terminal.sent), 1)
                self.assertEqual(application.get_ledger().holdings, ())
                # 用已发送请求生成固定外部事实，不由核心填写本地 order_id。
                scenario.terminal.sent = terminal.sent
                scenario.terminal.publish_fill()
                terminal.result = scenario.terminal.result
                completed = application.reconcile("request-1")
                self.assertEqual(completed.status, TaskStatus.COMPLETED)
                self.assertEqual(application.get_ledger().cash, Decimal(8998))
                self.assertEqual(application.get_ledger().holdings[0].quantity, 100)
