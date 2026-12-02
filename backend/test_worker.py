import sys
import os
import time
import asyncio

sys.path.insert(0, 'backend')

from app.workers.celery_app import celery_app
from app.modules.colorization.reconciliation import cancel_job
from app.modules.colorization.repositories import ColorizationJobRepository
from app.infrastructure.database.session import async_session_factory
from app.modules.colorization.models import ColorizationJob
from sqlalchemy import select
import asyncio

async def check_jobs():
    async with async_session_factory() as session:
        repo = ColorizationJobRepository(session)
        jobs = await repo.list()
        for j in jobs:
            print(f"Job: {j.id}, Estado: {j.estado}, Progreso: {j.progreso}, Mensaje: {j.mensaje}")
            if j.estado == 'colorizing':
                print(f"  -> Este trabajo está atrapado en colorizing, intenta cancelar con cancel_job")
                return j.id
    return None

async def main():
    print("=== Verificando trabajos pendientes ===")
    job_id = await check_jobs()
    
    if job_id:
        print(f"\nIntentando cancelar job {job_id}...")
        result = await cancel_job(job_id)
        print(f"Resultado cancelar: {result}")
        
        # Verificar estado después de cancelar
        async with async_session_factory() as session:
            repo = ColorizationJobRepository(session)
            jobs = await repo.list()
            for j in jobs:
                print(f"Job: {j.id}, Estado: {j.estado}")

if __name__ == "__main__":
    asyncio.run(main())
