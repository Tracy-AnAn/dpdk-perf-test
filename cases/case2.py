from common.registry import CaseSpec, register_case

register_case(CaseSpec(id="case2", fwd_mode="txonly", tx_side="dut", ports=1))
