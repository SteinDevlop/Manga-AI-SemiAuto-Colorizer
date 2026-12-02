import asyncio
import sys
import os

sys.path.insert(0, 'backend')

from app.infrastructure.database.session import async_session_factory
from app.modules.colorization.repositories import ColorizationJobRepository
from app.modules.colorization.models import ColorizationJob
from app.modules.model_registry.repositories import ModelManifestRepository
from app.ai_engine.adapters.onnx.colorization_engine import OnnxColorizationEngine
from app.infrastructure.storage.service import StorageService
from pathlib import Path
import asyncio

async def process_job():
    async with async_session_factory() as session:
        # Obtener el trabajo pendiente
        repo = ColorizationJobRepository(session)
        jobs = await repo.list()
        
        # Buscar el trabajo pendiente/colorizing
        pending_jobs = [j for j in jobs if j.estado in ('pending', 'colorizing')]
        
        if not pending_jobs:
            print("No hay trabajos pendientes")
            return
        
        job = pending_jobs[0]
        print(f"Procesando trabajo: {job.id}")
        print(f"Estado actual: {job.estado}")
        print(f"Modelo: {job.version_modelo}")
        
        # Obtener el manifiesto del modelo
        model_repo = ModelManifestRepository(session)
        manifest = await model_repo.get(manifest_id=job.parametros.get('model_id'))
        
        if not manifest:
            print(f"Modelo no encontrado: {job.parametros.get('model_id')}")
            return
        
        print(f"Modelo: {manifest.nombre_modelo} v{manifest.version}")
        print(f"Ruta archivo: {manifest.capacidades.get('ruta_archivo')}")
        
        # Actualizar estado a colorizing
        await repo.update(job.id, estado="colorizing", progreso=0, mensaje="Procesando colorización con modelo ONNX...")
        
        # Crear el motor de colorización ONNX
        checkpoint_path = manifest.capacidades.get('ruta_archivo')
        print(f"Checkpoint: {checkpoint_path}")
        
        engine = OnnxColorizationEngine(
            checkpoint_path=checkpoint_path,
            model_version=manifest.version,
            infer_size=512,
            sam_session=None,
            ort_device="cpu"
        )
        
        # Ejecutar colorización
        print("Ejecutando colorización...")
        result = engine.colorize(
            image_path=r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_frontend3.png',
            mask_references=[],
            palette={}
        )
        
        print(f"Resultado: {result}")
        
        # Actualizar el trabajo con el resultado
        await repo.update(
            job.id,
            estado="completed",
            progreso=100,
            mensaje="Colorización completada exitosamente",
            ruta_resultado=result.get('ruta_resultado'),
            version_modelo=result.get('version_modelo'),
            parametros=result.get('parametros')
        )
        
        print(f"\n✅ Trabajo completado!")
        print(f"  Job ID: {job.id}")
        print(f"  Resultado: {result.get('ruta_resultado')}")
        print(f"  Modelo: {result.get('version_modelo')}")
        print(f"  Parámetros: {result.get('parametros')}")

asyncio.run(process_job())