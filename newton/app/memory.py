import json, time, uuid
import numpy as np
from typing import List, Tuple
from sentence_transformers import SentenceTransformer
from qdrant_client import QdrantClient
from qdrant_client.models import Filter, FieldCondition, MatchValue
from neo4j import GraphDatabase
import redis.asyncio as aioredis


class AlfredMemory:
    def __init__(self, embed_model, qdrant_url, qdrant_collection, neo4j_uri, neo4j_user, neo4j_password, valkey_url, session_ttl_days=5, session_sim_threshold=0.78):
        self.embedder = SentenceTransformer(embed_model)
        self.qdrant = QdrantClient(url=qdrant_url)
        self.collection = qdrant_collection
        self.neo4j = GraphDatabase.driver(neo4j_uri, auth=(neo4j_user, neo4j_password))
        self.valkey = aioredis.from_url(valkey_url, decode_responses=True)
        self.session_ttl_sec = session_ttl_days * 86400
        self.session_sim_threshold = session_sim_threshold

    def embed(self, text: str) -> np.ndarray:
        return np.asarray(self.embedder.encode(text, normalize_embeddings=True), dtype=np.float32)

    async def match_or_create_session(self, text: str, speaker: str) -> Tuple[str, bool]:
        vec = self.embed(text)
        best_id, best_sim = None, -1.0
        for k in await self.valkey.keys("session:*"):
            raw = await self.valkey.get(k)
            if not raw: continue
            meta = json.loads(raw)
            if meta.get("owner") != speaker: continue
            sim = float(np.dot(vec, np.asarray(meta["centroid"], dtype=np.float32)))
            if sim > best_sim:
                best_sim, best_id = sim, meta["session_id"]
        if best_id and best_sim >= self.session_sim_threshold:
            return best_id, False
        sid = str(uuid.uuid4())
        await self.valkey.set(f"session:{sid}", json.dumps({"session_id": sid, "owner": speaker, "created_at": time.time(), "centroid": vec.tolist(), "history": []}), ex=self.session_ttl_sec)
        return sid, True

    async def append_turn(self, session_id: str, role: str, content: str):
        key = f"session:{session_id}"
        raw = await self.valkey.get(key)
        if not raw: return
        meta = json.loads(raw)
        meta["history"].append({"role": role, "content": content, "ts": time.time()})
        await self.valkey.set(key, json.dumps(meta), ex=self.session_ttl_sec)

    async def get_history(self, session_id: str) -> List[dict]:
        raw = await self.valkey.get(f"session:{session_id}")
        return json.loads(raw).get("history", []) if raw else []

    def search_vectors_acl(self, query: str, owner: str, room: str = "home", limit: int = 5) -> List[str]:
        hits = self.qdrant.search(collection_name=self.collection, query_vector=self.embed(query).tolist(), query_filter=Filter(must=[FieldCondition(key="owner", match=MatchValue(value=owner))]), limit=limit)
        return [h.payload.get("text", "") for h in hits if h.payload]

    def search_graph_acl(self, owner: str, limit: int = 10) -> List[str]:
        with self.neo4j.session() as s:
            rows = s.run("MATCH (n:Entity)-[r]->(m:Entity) WHERE n.owner=$o AND n.valid_to IS NULL RETURN n.name AS src, type(r) AS rel, m.name AS dst LIMIT $l", o=owner, l=limit)
            return [f"{r['src']} -[{r['rel']}]-> {r['dst']}" for r in rows]
