from common.registry import CaseSpec, register_case

register_case(CaseSpec(id="case4", fwd_mode="rxonly", tx_side="tester", ports=2))
