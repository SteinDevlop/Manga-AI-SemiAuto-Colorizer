import psycopg2

conn = psycopg2.connect(host='localhost', port=5433, database='manga_colorizer', user='manga', password='manga_password')
cur = conn.cursor()
cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'colorization_jobs' ORDER BY ordinal_position;")
for row in cur.fetchall():
    print(row[0])
cur.close()
conn.close()