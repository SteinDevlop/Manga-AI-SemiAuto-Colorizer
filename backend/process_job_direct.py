import sys
sys.path.insert(0, 'backend')

import asyncio
import psycopg2
import numpy as np
import cv2
import uuid
from pathlib import Path
from app.ai_engine.adapters.onnx.colorization_engine import OnnxColorizationEngine

# Configuración de base de datos (misma que Docker)
DB_CONFIG = {
    'host': 'localhost',
    'port': 5433,
    'database': 'manga_colorizer',
    'user': 'manga',
    'password': 'manga_password'
}

async def process_job():
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    
    print("Conectado a PostgreSQL")
    
    # Obtener el trabajo pendiente (el que está en estado colorizing)
    cur.execute("""
        SELECT id, job_id, estado, progreso, mensaje, version_modelo, 
               parametros, created_at, updated_at
        FROM colorization_jobs 
        WHERE estado IN ('pending', 'colorizing')
        ORDER BY created_at DESC
        LIMIT 1
    """)
    
    row = cur.fetchone()
    if not row:
        print("No hay trabajos pendientes")
        conn.close()
        return
    
    job_id_db, job_id_uuid, estado, progreso, mensaje, version_modelo, parametros, created_at, updated_at = row
    
    print(f"Trabajo encontrado: ID={job_id_uuid}, Estado={estado}, Progreso={progreso}%")
    print(f"Modelo: {version_modelo}")
    print(f"Parametros: {parametros}")
    
    # Verificar si hay una imagen de entrada
    # Necesitamos encontrar la imagen de entrada del análisis
    cur.execute("""
        SELECT p.ruta_archivo 
        FROM pages p 
        JOIN colorization_jobs cj ON p.id::text = cj.parametros::text
        WHERE cj.id = %s
    """, (job_id_db,))
    
    page_row = cur.fetchone()
    if page_row:
        image_path = page_row[0]
    else:
        # Si no se encuentra, usar la imagen de prueba
        image_path = r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_frontend3.png'
        print(f"Usando imagen de prueba: {image_path}")
    
    print(f"Procesando imagen: {image_path}")
    
    # Crear el motor de colorización ONNX
    engine = OnnxColorizationEngine(
        checkpoint_path=r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\backend\data\models\v6_generator_light.onnx',
        model_version=version_modelo,
        infer_size=512,
        sam_session=None,
        ort_device="cpu"
    )
    
    # Ejecutar colorización
    print("Ejecutando colorización...")
    result = engine.colorize(
        image_path=image_path,
        mask_references=[],
        palette={}
    )
    
    print(f"Resultado: {result}")
    
    # Actualizar el trabajo con el resultado
    cur.execute("""
        UPDATE colorization_jobs 
        SET estado = 'completed',
            progreso = 100,
            mensaje = 'Colorización completada',
            ruta_resultado = %s,
            version_modelo = %s,
            parametros = %s::jsonb,
            updated_at = NOW()
        WHERE id = %s
    """, (
        result.get('ruta_resultado'),
        result.get('version_modelo'),
        json.dumps(result.get('parametros')),
        job_id_db
    ))
    
    conn.commit()
    
    print(f"\n✅ Trabajo completado exitosamente!")
    print(f"  Job ID: {job_id_uuid}")
    print(f"  Resultado: {result.get('ruta_resultado')}")
    print(f"  Modelo: {result.get('version_modelo')}")
    print(f"  Parámetros: {result.get('parametros')}")
    
    conn.close()

if __name__ == "__main__":
    asyncio.run(process_job())
