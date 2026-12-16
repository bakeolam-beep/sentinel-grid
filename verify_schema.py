import sqlite3
c = sqlite3.connect('data/sentinel.db')
t = c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name!='sqlite_sequence'").fetchall()
print('Tables:', len(t))
for x in t:
    print(' -', x[0])
print('Schema v:', c.execute('PRAGMA user_version').fetchone()[0])