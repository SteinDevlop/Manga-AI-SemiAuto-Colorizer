from PIL import Image
import os

img = Image.new('RGB', (400, 400), color='white')
pixels = img.load()
for i in range(400):
    for y in range(400):
        if (i + y) % 3 == 0:
            pixels[i, y] = (0, 0, 0)
        elif (i * 2 + y) % 5 == 0:
            pixels[i, y] = (200, 200, 200)
        else:
            pixels[i, y] = (255, 255, 255)

output_path = r'C:\Users\Steinman\Proyectos\Manga-AI-SemiAuto-Colorizer\model-creation\dataset\unified\pairs\pair_000255\input_frontend8.png'
img.save(output_path)
print(f'Imagen creada: {output_path}')
print(f'Tamaño: {os.path.getsize(output_path)} bytes')