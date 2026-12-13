import os
import uuid
from datetime import datetime
from contextlib import asynccontextmanager
import httpx

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy import text

# Settings
DB_URL     = os.getenv("DB_URL")
CLUSTER_ID = os.getenv("CLUSTER_ID")

# Database connection
engine   = create_async_engine(DB_URL)
sessions = async_sessionmaker(engine)

# What a new entity looks like when you create one
class CreateEntity(BaseModel):
    name:         str
    entity_type:  str
    jurisdiction: str

# App startup — creates the table if it doesn't exist
@asynccontextmanager
async def lifespan(app: FastAPI):
    async with engine.begin() as conn:
        await conn.execute(text("""
            CREATE TABLE IF NOT EXISTS entities (
                entity_id    TEXT PRIMARY KEY,
                name         TEXT NOT NULL,
                entity_type  TEXT NOT NULL,
                jurisdiction TEXT NOT NULL,
                owner        TEXT NOT NULL,
                created_at   TIMESTAMPTZ DEFAULT NOW()
            )
        """))
    print(f"Winston is up. Database ready.")
    yield
    await engine.dispose()

app = FastAPI(title=f"{CLUSTER_ID.capitalize()} — Cluster", lifespan=lifespan)
# Create an entity
@app.post("/entities", status_code=201)
async def create_entity(req: CreateEntity):
    entity_id = str(uuid.uuid4())
    async with sessions() as db:
        await db.execute(text("""
            INSERT INTO entities (entity_id, name, entity_type, jurisdiction, owner)
            VALUES (:entity_id, :name, :entity_type, :jurisdiction, :owner)
        """), {
            "entity_id":    entity_id,
            "name":         req.name,
            "entity_type":  req.entity_type,
            "jurisdiction": req.jurisdiction,
            "owner":        CLUSTER_ID,
        })
        await db.commit()
    
    import httpx
    crs_url = os.getenv("CRS_URL", "http://localhost:8000")
    async with httpx.AsyncClient() as client:
        await client.post(f"{crs_url}/register", json={
            "entity_id": entity_id,
            "owner_cluster": CLUSTER_ID,
            "cluster_endpoint": f"http://{CLUSTER_ID}:8001"
        })
    
    return {"entity_id": entity_id, "name": req.name, "owner": CLUSTER_ID}
# List all entities
@app.get("/entities")
async def list_entities():
    async with sessions() as db:
        result = await db.execute(text("SELECT * FROM entities ORDER BY created_at DESC"))
        rows = result.mappings().all()
    return [dict(row) for row in rows]

# Get one entity by ID
@app.get("/entities/{entity_id}")
async def get_entity(entity_id: str):
    async with sessions() as db:
        result = await db.execute(
            text("SELECT * FROM entities WHERE entity_id = :id"),
            {"id": entity_id}
        )
        row = result.mappings().first()
    if not row:
        raise HTTPException(status_code=404, detail="Entity not found")
    return dict(row)

# Update an entity
@app.put("/entities/{entity_id}")
async def update_entity(entity_id: str, req: CreateEntity):
    async with sessions() as db:
        result = await db.execute(
            text("SELECT * FROM entities WHERE entity_id = :id"),
            {"id": entity_id}
        )
        if not result.mappings().first():
            raise HTTPException(status_code=404, detail="Entity not found")
        
        await db.execute(text("""
            UPDATE entities 
            SET name = :name, entity_type = :entity_type, jurisdiction = :jurisdiction
            WHERE entity_id = :entity_id
        """), {
            "entity_id": entity_id,
            "name": req.name,
            "entity_type": req.entity_type,
            "jurisdiction": req.jurisdiction
        })
        await db.commit()
    return {"entity_id": entity_id, "updated": True}

# Delete an entity
@app.delete("/entities/{entity_id}")
async def delete_entity(entity_id: str):
    async with sessions() as db:
        result = await db.execute(
            text("SELECT * FROM entities WHERE entity_id = :id"),
            {"id": entity_id}
        )
        if not result.mappings().first():
            raise HTTPException(status_code=404, detail="Entity not found")
        
        await db.execute(
            text("DELETE FROM entities WHERE entity_id = :id"),
            {"id": entity_id}
        )
        await db.commit()
    return {"entity_id": entity_id, "deleted": True}


@app.get("/detect/{entity_id}")
async def detect_entity(entity_id: str):
    import httpx
    crs_url = os.getenv("CRS_URL", "http://localhost:8000")
    
    async with httpx.AsyncClient() as client:
        lookup = await client.get(f"{crs_url}/lookup/{entity_id}")
        
        if lookup.status_code == 404:
            raise HTTPException(status_code=404, detail="Entity not found in registry")
        
        data = lookup.json()
        owner = data["owner_cluster"]
        endpoint = data["cluster_endpoint"]
        
        if owner == CLUSTER_ID:
            entity = await get_entity(entity_id)
            return {"source": "local", "entity": entity}
        
        entity_response = await client.get(f"{endpoint}/entities/{entity_id}")
        entity_response.raise_for_status()
        
        return {
            "source": f"fetched_from_{owner}",
            "cache_hit": data.get("cache_hit", False),
            "entity": entity_response.json()
        }
