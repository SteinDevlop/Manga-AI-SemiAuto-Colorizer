import asyncio
import sys
sys.path.insert(0, 'C:/Users/Steinman/Proyectos/Manga-AI-SemiAuto-Colorizer/backend')

from app.infrastructure.database.session import async_session_factory
from app.modules.colorization.repositories import ColorizationJobRepository
from app.modules.colorization.models import ColorizationJob
from app.ai_engine.adapters.onnx.colorization_engine import OnnxColorizationEngine
from app.infrastructure.storage.service import StorageService
from sqlalchemy import select
from pathlib import Path
import asyncio
import os

async def process_pending_job():
    async with async_session_factory() as session:
        repo = ColorizationJobRepository(session)
        jobs = await repo.list()
        
        pending_jobs = [j for j in jobs if j.estado in ('pending', 'colorizing')]
        
        if not pending_jobs:
            print("No hay trabajos pendientes")
            return
        
        job = pending_jobs[0]
        print(f"Procesando trabajo: {job.id}")
        print(f"Estado: {job.estado}")
        print(f"Parametros: {job.parametros}")
        print(f"Modelo: {job.version_modelo}")
        
        # Obtener el modelo del registry
        from app.modules.model_registry.repositories import ModelManifestRepository
        model_repo = ModelManifestRepository(session)
        manifest = await model_repo.get(manifest_id=job.parametros.get('model_id'))
        
        if not manifest:
            print(f"Modelo no encontrado: {job.parametros.get('model_id')}")
            return
        
        print(f"Modelo: {manifest.nombre_modelo} v{manifest.version}")
        print(f"Ruta checkpoint: {manifest.capacidades.get('ruta_archivo')}")
        
        # Actualizar estado a colorizing
        await repo.update(job.id, estado="colorizing", progreso=0, mensaje="Procesando con motor ONNX...")
        
        # Crear el engine de colorización
        checkpoint_path = manifest.capacidades.get('ruta_archivo')
        print(f"Usando checkpoint: {checkpoint_path}")
        
        engine = OnnxColorizationEngine(
            checkpoint_path=checkpoint_path,
            model_version=manifest.version,
            infer_size=512,
            sam_session=None,
            ort_device="cpu"
        )
        
        # Usar la misma imagen que se usó originalmente
        image_path = r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_frontend3.png'
        print(f"Procesando imagen: {image_path}")
        
        result = engine.colorize(
            image_path=image_path,
            mask_references=[],
            palette={}
        )
        
        print(f"Resultado obtenido: {result}")
        
        # Actualizar el trabajo
        await repo.update(
            job.id,
            estado="completed",
            progreso=100,
            mensaje="Colorización completada con modelo ONNX",
            ruta_resultado=result.get('ruta_resultado'),
            version_modelo=result.get('version_modelo'),
            parametros=result.get('parametros')
        )
        
        print(f"\n✅ TRABAJO COMPLETADO:")
        print(f"  Job ID: {job.id}")
        print(f"  Resultado: {result.get('ruta_resultado')}")
        print(f"  Modelo: {result.get('version_modelo')}")
        print(f"  Params: {result.get('parametros')}")

asyncio.run(process_job())