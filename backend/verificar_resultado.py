import urllib.request
import json
from PIL import Image
import numpy as np

# Leer token
with open(r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\api_token.txt', 'r') as f:
    token = f.read().strip()

# El job_id del trabajo completado
job_id = '8f703e5a-cc86-4558-a5f8-1ee5a6c29c55'

# 1. Descargar el resultado
print("Descargando resultado...")
req = urllib.request.Request(
    f'http://127.0.0.1:8000/api/v1/colorizations/{job_id}/result',
    headers={'Authorization': f'Bearer {token}'}
)
resp = urllib.request.urlopen(req)
image_data = resp.read()

output_path = r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_proyecto_via_frontend.png'
with open(output_path, 'wb') as f:
    f.write(image_data)
print(f"Resultado descargado: {output_path}")
print(f"Tamaño: {len(image_data)} bytes")

# 2. Comparar con el objetivo
img_objetivo = cv2.imread(r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_objetivo.png')
img_proyecto = cv2.imread(output_path)

print(f"\nImagen objetivo: {img_objetivo.shape}")
print(f"Imagen resultado: {img_proyecto.shape}")

# Redimensionar si es necesario
if img_objetivo.shape != img_proyecto.shape:
    img_resultado = cv2.resize(img_proyecto, (img_objetivo.shape[1], img_objetivo.shape[0]))
else:
    img_resultado = img_proyecto

# Calcular similitud
diff = cv2.absdiff(img_objetivo, img_resultado)
diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
similar_pixels = np.sum(diff_gray < 10)
total_pixels = diff_gray.shape[0] * diff_gray.shape[1]
similitud = (similar_pixels / total_pixels) * 100

print(f"\n=== RESULTADO ===")
print(f"Píxeles similares (diff<10): {similar_pixels}/{total_pixels}")
print(f"Similitud: {similitud:.2f}%")

if similitud >= 95:
    print("✅ SIMILITUD >= 95%: ¡OBJETIVO ALCANZADO!")
else:
    print(f"❌ Similitud menor al 95%. Necesita mejorar el modelo o los parámetros.")