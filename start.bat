@echo off
rem EVA'yı lokal açar. TOP_TOP 3000 ve 8000 portlarını kullandığı için EVA başka portlarda çalışır:
rem   web (arayüz): http://localhost:3300   api: http://localhost:8300
rem Her parça ayrı pencerede açılır; kapatmak için pencereyi kapatman yeterli.
setlocal
set ROOT=%~dp0
set WEB_PORT=3300
set API_PORT=8300

rem Backend'e arayüzün yeni adresini söylüyoruz (CORS, passkey ve e-posta linkleri bu adrese göre çalışır).
set EVA_CORS_ORIGINS=["http://localhost:%WEB_PORT%"]
set EVA_WEBAUTHN_ORIGINS=["http://localhost:%WEB_PORT%"]
set EVA_WEB_URL=http://localhost:%WEB_PORT%
rem Arayüze API'nin adresini söylüyoruz (.env.local'daki 8000'in yerine geçer).
set NEXT_PUBLIC_API_URL=http://localhost:%API_PORT%

start "EVA API (%API_PORT%)" cmd /k "cd /d %ROOT%backend && uv run uvicorn app.main:app --reload --port %API_PORT%"
start "EVA WEB (%WEB_PORT%)" cmd /k "cd /d %ROOT%frontend && npx next dev -p %WEB_PORT%"

rem Arayüz derlenirken biraz bekleyip tarayıcıyı açar.
timeout /t 8 /nobreak >nul
start "" http://localhost:%WEB_PORT%
endlocal
