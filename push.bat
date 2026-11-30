@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1

rem ============================================================
rem  PCBMakingTool one-click publish: GitHub + npm
rem
rem  Usage:
rem    push.bat                      default commit message (timestamp)
rem    push.bat "feat: add netclass" custom commit message
rem    push.bat "feat: xxx" --npm    also publish to npm
rem    push.bat --npm                npm publish with default message
rem    push.bat "xxx" --force        skip selftest guard
rem
rem  Env override (optional):
rem    set PCBMT_REPO=https://github.com/you/your-repo.git
rem
rem  NOTE: keep this file in the pcb-making-tool folder root.
rem        Works even if the folder path contains spaces or brackets.
rem ============================================================

rem ---- run from the folder this .bat lives in ----
cd /d "%~dp0"
if not exist "core.py" goto :wrong_dir

set "REPO=https://github.com/HBrOcean/pcb-making-tool.git"
if not "%PCBMT_REPO%"=="" set "REPO=%PCBMT_REPO%"
set "BRANCH=main"
set "DO_NPM=0"
set "SKIP_TEST=0"
set "MSG=%~1"

if /i "%~1"=="--npm" set "DO_NPM=1"
if /i "%~1"=="--npm" set "MSG="
if /i "%~2"=="--npm" set "DO_NPM=1"
if /i "%~3"=="--npm" set "DO_NPM=1"
if /i "%~1"=="--force" set "SKIP_TEST=1"
if /i "%~2"=="--force" set "SKIP_TEST=1"
if /i "%~3"=="--force" set "SKIP_TEST=1"
if "%MSG%"=="" set "MSG=update %DATE% %TIME%"

echo.
echo ============================================
echo   PCBMakingTool  -^>  GitHub / npm
echo ============================================
echo   repo : %REPO%
echo   msg  : %MSG%
echo   npm  : %DO_NPM%
echo.

where git >nul 2>&1
if errorlevel 1 goto :no_git

rem ---------- 1. init ----------
if exist ".git" goto :already_init
echo [1/8] git init
git init >nul || goto :fail
git branch -M %BRANCH% >nul 2>&1
goto :init_done
:already_init
echo [1/8] repo already initialized
:init_done

rem ---------- 2. identity ----------
git config user.name >nul 2>&1
if errorlevel 1 git config user.name "Oceaniat"
git config user.email >nul 2>&1
if errorlevel 1 git config user.email "oceaniat@users.noreply.github.com"

rem ---------- 3. remote ----------
echo [2/8] configure remote
git remote get-url origin >nul 2>&1
if errorlevel 1 goto :add_remote
git remote set-url origin %REPO% || goto :fail
goto :remote_done
:add_remote
git remote add origin %REPO% || goto :fail
:remote_done

rem ---------- 4. selftest guard ----------
echo [3/8] selftest guard
if "%SKIP_TEST%"=="1" goto :skip_test
call :findpy
if not defined PYEXE goto :skip_test
set "PYTHONUTF8=1"
%PYEXE% -X utf8 tests\selftest.py >"%TEMP%\pcbmt_selftest.log" 2>&1
if not errorlevel 1 goto :test_ok
echo [ERROR] selftest failed. Log: %TEMP%\pcbmt_selftest.log
type "%TEMP%\pcbmt_selftest.log"
echo.
echo   Fix the tests, or push anyway:  push.bat "msg" --force
goto :end_fail
:test_ok
echo       selftest OK
goto :after_test
:skip_test
echo       skipped --force
:after_test

rem ---------- 5. commit ----------
echo [4/8] stage and commit
git add -A || goto :fail
git commit -m "%MSG%" >nul 2>&1
if errorlevel 1 echo       nothing to commit, continue

rem ---------- 6. push ----------
echo [5/8] push to %BRANCH%
git push -u origin %BRANCH% || goto :fail

rem ---------- 7. tag ----------
set "VER="
where node >nul 2>&1
if errorlevel 1 goto :no_ver
node -e "console.log(require('./package.json').version)" > .ver.tmp 2>nul
if exist .ver.tmp set /p VER=<.ver.tmp
if exist .ver.tmp del .ver.tmp >nul 2>&1
if not defined VER goto :no_ver
echo [6/8] tag v!VER!
git tag -f "v!VER!" >nul 2>&1
git push -f origin "v!VER!" || goto :fail
goto :tag_done
:no_ver
echo [6/8] skip tag  ^(node or package.json not found^)
:tag_done

rem ---------- 8. npm ----------
if not "%DO_NPM%"=="1" goto :no_npm
echo [7/8] npm publish
where npm >nul 2>&1
if errorlevel 1 goto :no_npm_exe
call npm publish --access public || goto :fail
echo [8/8] done
goto :npm_done
:no_npm_exe
echo [ERROR] npm not found. Install Node.js first.
goto :end_fail
:no_npm
echo [7/8] skip npm publish  ^(add --npm to enable^)
echo [8/8] done
:npm_done

echo.
echo ============================================
echo   OK
echo   GitHub : https://github.com/HBrOcean/pcb-making-tool
echo   npm    : https://www.npmjs.com/package/pcb-making-tool
echo ============================================
goto :end_ok

rem ---------- find a real Python 3.9+ ----------
rem tries python / python3 / py, filters out the Microsoft Store stub
:findpy
for %%P in (python python3 py) do (
  %%P -c "import sys;sys.exit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1 && (
    set "PYEXE=%%P"
    goto :eof
  )
)
goto :eof

:wrong_dir
echo [ERROR] push.bat must stay in the pcb-making-tool folder root.
echo         Current folder: %CD%
goto :end_fail

:no_git
echo [ERROR] git not found. Install Git for Windows first.
goto :end_fail

:fail
echo.
echo [FAILED] see the error above.
goto :end_fail

:end_ok
endlocal & exit /b 0

:end_fail
endlocal & exit /b 1
