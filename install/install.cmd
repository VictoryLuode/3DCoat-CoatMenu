@echo off
setlocal DisableDelayedExpansion
set "SCRIPT=%~dp0install.py"
set "COAT_PY="
set "PROBE=import sys; sys.exit(sys.version_info[:2] < (3, 8))"

rem Windows 2026 moved Python to ProgramData. Restrict the search to product
rem folders. Probe interpreters before using them, including older profiles.
if defined ProgramData (
    for /d %%D in ("%ProgramData%\3DCoat*" "%ProgramData%\Pilgway\3DCoat*" "%ProgramData%\Pilgway") do (
        for /d %%P in ("%%~D\python*") do for %%I in ("%%~P\python.exe" "%%~P\Scripts\python.exe") do if not defined COAT_PY if exist "%%~I" (
            "%%~I" -c "%PROBE%" >nul 2>nul
            if not errorlevel 1 set "COAT_PY=%%~I"
        )
    )
)
if defined COAT_PY goto :run

rem Prefer a deliberately selected data folder to an unrelated Documents profile.
set "SELECTED=%COATMENU_DOCUMENTS%"
if /i "%~1"=="--documents" set "SELECTED=%~2"
if /i "%~2"=="--documents" set "SELECTED=%~3"
if defined SELECTED (
    for /d %%D in ("%SELECTED%" "%SELECTED%\3DCoat*") do if exist "%%~D\UserPrefs\" (
        for /d %%P in ("%%~D\python-*") do if not defined COAT_PY if exist "%%~P\python.exe" (
            "%%~P\python.exe" -c "%PROBE%" >nul 2>nul
            if not errorlevel 1 set "COAT_PY=%%~P\python.exe"
        )
    )
)
if defined COAT_PY goto :run

rem Older builds unpack Python alongside UserPrefs.
set "DOCS="
for /f "tokens=2,*" %%A in ('reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders" /v Personal 2^>nul ^| findstr /i "Personal"') do set "DOCS=%%B"
for %%R in ("%DOCS%" "%USERPROFILE%\Documents" "%USERPROFILE%\OneDrive\Documents" "%USERPROFILE%\OneDrive - Personal\Documents") do (
    if not "%%~R"=="" for /d %%D in ("%%~R\3DCoat*") do if exist "%%~D\UserPrefs\" (
        for /d %%P in ("%%~D\python-*") do if not defined COAT_PY if exist "%%~P\python.exe" (
            "%%~P\python.exe" -c "%PROBE%" >nul 2>nul
            if not errorlevel 1 set "COAT_PY=%%~P\python.exe"
        )
    )
)
if defined COAT_PY goto :run

py -3 -c "%PROBE%" >nul 2>nul
if not errorlevel 1 (
    py -3 "%SCRIPT%" %*
    goto :done
)
for /f "delims=" %%P in ('where python 2^>nul') do if not defined COAT_PY (
    echo "%%~P" | findstr /i "WindowsApps" >nul
    if errorlevel 1 (
        "%%~P" -c "%PROBE%" >nul 2>nul
        if not errorlevel 1 set "COAT_PY=%%~P"
    )
)
if defined COAT_PY goto :run
echo No usable Python found. Start 3DCoat once or run install.py with Python 3.8+.
set "RESULT=1"
goto :finish

:run
echo Using Python "%COAT_PY%"
"%COAT_PY%" "%SCRIPT%" %*
:done
set "RESULT=%ERRORLEVEL%"
:finish
if not defined COATMENU_NO_PAUSE pause
exit /b %RESULT%
