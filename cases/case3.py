from common.registry import CaseSpec, register_case

register_case(CaseSpec(id="case3", fwd_mode="io", tx_side="tester", ports=1))
