"""生成 Semantica Explorer 演示图数据。

运行方式：
    .venv/Scripts/python.exe scripts/make_demo_graph.py

产出 examples/demo_graph.json，可直接用于启动仪表盘：
    .venv/Scripts/semantica-explorer.exe --graph examples/demo_graph.json
"""

from pathlib import Path

from semantica.context import ContextGraph


def build_demo_graph() -> ContextGraph:
    """构建一个包含供应商选择决策链的示例上下文图。"""
    graph = ContextGraph(advanced_analytics=True)

    nodes = [
        {"id": "org_acme", "type": "organization", "properties": {"name": "Acme 医疗集团", "industry": "healthcare"}},
        {"id": "vendor_aws", "type": "vendor", "properties": {"name": "AWS", "service": "cloud"}},
        {"id": "vendor_azure", "type": "vendor", "properties": {"name": "Azure", "service": "cloud"}},
        {"id": "policy_hipaa", "type": "policy", "properties": {"name": "HIPAA 合规要求", "region": "us"}},
        {"id": "workload_phi", "type": "workload", "properties": {"name": "受保护健康数据平台", "sensitivity": "high"}},
        {"id": "team_platform", "type": "team", "properties": {"name": "平台工程团队", "size": 12}},
    ]
    graph.add_nodes(nodes)

    edges = [
        {"source_id": "org_acme", "target_id": "workload_phi", "type": "operates", "weight": 1.0},
        {"source_id": "workload_phi", "target_id": "policy_hipaa", "type": "governed_by", "weight": 1.0},
        {"source_id": "vendor_aws", "target_id": "policy_hipaa", "type": "supports", "weight": 0.9},
        {"source_id": "vendor_azure", "target_id": "policy_hipaa", "type": "supports", "weight": 0.8},
        {"source_id": "team_platform", "target_id": "vendor_aws", "type": "prefers", "weight": 0.7},
        {"source_id": "org_acme", "target_id": "team_platform", "type": "owns", "weight": 1.0},
    ]
    graph.add_edges(edges)

    graph.record_decision(
        decision_id="decision_cloud_vendor",
        category="vendor_selection",
        scenario="为 HIPAA 工作负载选择云服务商",
        reasoning="AWS 提供 BAA、成熟的 HIPAA 工具链，团队已有相关经验",
        outcome="selected_aws",
        confidence=0.93,
        entities=["vendor_aws", "vendor_azure", "policy_hipaa"],
        decision_maker="platform-team",
        metadata={"region": "us-east-1", "review_cycle": "annual"},
    )
    graph.record_decision(
        decision_id="decision_data_residency",
        category="compliance",
        scenario="确定受保护健康数据的存储区域",
        reasoning="监管要求数据必须留在美国境内，选择 us-east-1 主区域",
        outcome="approved",
        confidence=0.88,
        entities=["policy_hipaa", "workload_phi"],
        decision_maker="compliance-office",
    )

    return graph


def main() -> None:
    """构建图并写入 JSON 文件。"""
    output_path = Path(__file__).resolve().parent.parent / "examples" / "demo_graph.json"
    graph = build_demo_graph()
    graph.save_to_file(output_path)
    print(f"已生成演示图: {output_path}")
    print(f"节点数: {len(graph.nodes)}  边数: {len(graph.edges)}")


if __name__ == "__main__":
    main()