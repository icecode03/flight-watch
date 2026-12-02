@echo off
setlocal EnableExtensions
cd /d "%~dp0"
echo.
echo == Flight Watch - push to GitHub ==
echo.
echo 1. Create an EMPTY PUBLIC repo on github.com first (no README).
echo 2. Paste its URL below, e.g. https://github.com/yourname/flight-watch.git
echo.
set /p REPO_URL=Repo URL: 
if "%REPO_URL%"=="" goto no_url
where git >nul 2>nul
if errorlevel 1 goto no_git
git remote remove origin >nul 2>nul
git remote add origin "%REPO_URL%"
echo.
echo Pushing... A login window may appear on first run.
git push -u origin main
echo.
echo If push succeeded, go to the repo page:
echo   Actions - enable workflow - Run workflow
echo   Settings - Secrets - add PUSHPLUS_TOKEN (optional)
echo   Settings - Pages - main /docs
echo.
pause
exit /b 0
:no_url
echo No URL entered, exit.
pause
exit /b 1
:no_git
echo Git is not in PATH. Install Git for Windows, then run this again.
pause
exit /b 1