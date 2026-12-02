import asyncio
import sys
import psycopg2
import json
import os
from pathlib import Path

sys.path.insert(0, 'backend')

from app.ai_engine.adapters.onnx.colorization_engine import OnnxColorizationEngine

DB_CONFIG = {
    'host': 'localhost',
    'port': 5433,
    'database': 'manga_colorizer',
    'user': 'manga',
    'password': 'manga_password'
}

IMAGE_PATH = r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_frontend7.png'
CHECKPOINT_PATH = r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\backend\data\models\v6_generator_light.onnx'

def process_job():
    conn = psycopg2.connect(**DB_CONFIG)
    cur = conn.cursor()
    
    print("Conectado a PostgreSQL")
    
    # Obtener el trabajo pendiente (estado colorizing o pending)
    cur.execute("""
        SELECT id, estado, progreso, mensaje, version_modelo, parametros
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
    
    job_id_db, estado, progreso, mensaje, version_modelo, parametros = row
    
    print(f"Trabajo encontrado: ID={job_id_db}, Estado={estado}, Progreso={progreso}%")
    print(f"Modelo: {version_modelo}")
    print(f"Parametros: {parametros}")
    
    # Crear el motor de colorización ONNX
    engine = OnnxColorizationEngine(
        checkpoint_path=CHECKPOINT_PATH,
        model_version=version_modelo,
        infer_size=512,
        sam_session=None,
        ort_device="cpu"
    )
    
    # Ejecutar colorización
    print("Ejecutando colorización con modelo ONNX...")
    result = engine.colorize(
        image_path=IMAGE_PATH,
        mask_references=[],
        palette={}
    )
    
    print(f"Resultado: {result}")
    
    # Actualizar el trabajo en la base de datos
    cur.execute("""
        UPDATE colorization_jobs 
        SET estado = 'completed',
            progreso = 100,
            mensaje = %s,
            ruta_resultado = %s,
            version_modelo = %s,
            parametros = %s,
            updated_at = NOW()
        WHERE id = %s
    """, (
        "Colorización completada con modelo ONNX",
        result.get('ruta_resultado'),
        result.get('version_modelo'),
        json.dumps(result.get('parametros')),
        job_id_db
    ))
    
    conn.commit()
    
    print(f"\n✅ TRABAJO COMPLETADO:")
    print(f"  Job ID: {job_id_db}")
    print(f"  Resultado: {result.get('ruta_resultado')}")
    print(f"  Modelo: {result.get('version_modelo')}")
    print(f"  Parámetros: {result.get('parametros')}")
    
    conn.close()

if __name__ == "__main__":
    process_job()
