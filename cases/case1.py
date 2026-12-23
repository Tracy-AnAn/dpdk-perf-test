from common.registry import CaseSpec, register_case

register_case(CaseSpec(id="case1", fwd_mode="rxonly", tx_side="tester", ports=1))
