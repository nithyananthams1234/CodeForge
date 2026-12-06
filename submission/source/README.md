# Source Location and Startup

The runnable React/Vite and FastAPI source is maintained in the project root;
it is not copied into this submission directory.

Start the backend with the project's Python environment:

```powershell
Set-Location D:\Projects\CodeForge\backend
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

In another PowerShell window, start the frontend with its API target set to the
backend above:

```powershell
Set-Location D:\Projects\CodeForge\frontend
$env:VITE_API_URL = "http://127.0.0.1:8001"
npm run dev -- --host localhost --port 5174
```

Never put provider credentials in frontend configuration. The backend reads
provider configuration from its ignored `.env` file.
