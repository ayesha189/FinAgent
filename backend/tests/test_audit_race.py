import threading
import requests

BASE = "http://localhost:8000"
EMAIL = "musfira.umar93@gmail.com"     # apna asli user email
PASSWORD = "123456123456"      # us user ka password

def do_login():
    requests.post(f"{BASE}/auth/login", json={"email": EMAIL, "password": PASSWORD})

threads = [threading.Thread(target=do_login) for _ in range(20)]
for t in threads:
    t.start()
for t in threads:
    t.join()

# verify ke liye login karke token lein
tok = requests.post(f"{BASE}/auth/login",
                    json={"email": EMAIL, "password": PASSWORD}).json()["access_token"]
r = requests.get(f"{BASE}/audit/verify", headers={"Authorization": f"Bearer {tok}"})
print(r.json())