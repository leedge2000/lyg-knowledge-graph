// 粮油知识图谱 · Neo4j 图副本初始化
// 图副本由 PostgreSQL 重建，此处只定义标识约束与查询索引。
// 执行：cypher-shell -u neo4j -p <密码> -f /var/lib/neo4j/import/init.cypher

// 实体唯一标识：与 PostgreSQL entities.id 一致，保证同步幂等
CREATE CONSTRAINT entity_id_unique IF NOT EXISTS
FOR (n:Entity) REQUIRE n.id IS UNIQUE;

// 关系唯一标识：与 PostgreSQL relationships.id 一致
CREATE CONSTRAINT relationship_id_unique IF NOT EXISTS
FOR ()-[r:RELATED]-() REQUIRE r.id IS UNIQUE;

// 按类型与时间过滤
CREATE INDEX entity_type_idx IF NOT EXISTS
FOR (n:Entity) ON (n.entity_type);

CREATE INDEX entity_recorded_idx IF NOT EXISTS
FOR (n:Entity) ON (n.recorded_at);

// 按名称检索
CREATE INDEX entity_label_idx IF NOT EXISTS
FOR (n:Entity) ON (n.pref_label);

// 按关系类型过滤（Neo4j 5 支持关系属性索引）
CREATE INDEX relationship_type_idx IF NOT EXISTS
FOR ()-[r:RELATED]-() ON (r.rel_type);