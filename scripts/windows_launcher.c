// The aggregate package pairs runtime/launch (Unix) with runtime/launch.exe.
// Build this tiny selector for x64. Windows 11 on Arm runs it under emulation,
// then launches the native ARM64 server. Single-platform ZIPs skip this step.
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0a00
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

int wmain(int argc, wchar_t **argv) {
    if (argc != 2 || wcscmp(argv[1], L"serve") != 0) return 2;
    USHORT process, native;
    if (!IsWow64Process2(GetCurrentProcess(), &process, &native)) return 3;
    const wchar_t *arch;
    switch (native) {
        case IMAGE_FILE_MACHINE_AMD64: arch = L"x64"; break;
        case IMAGE_FILE_MACHINE_ARM64: arch = L"arm64"; break;
        default: return 4;
    }

    static wchar_t path[32768], command[32768];
    DWORD size = GetModuleFileNameW(NULL, path, ARRAYSIZE(path));
    if (!size || size >= ARRAYSIZE(path)) return 5;
    wchar_t *name = wcsrchr(path, L'\\');
    if (!name || size + 64 >= ARRAYSIZE(path)) return 5;
    if (swprintf(name + 1, 64, L"windows-%ls\\telegram-local.exe", arch) < 0 ||
        swprintf(command, ARRAYSIZE(command), L"\"%ls\" serve", path) < 0) return 5;

    STARTUPINFOW startup = {0};
    PROCESS_INFORMATION child = {0};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    startup.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    startup.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (!CreateProcessW(path, command, NULL, NULL, TRUE, 0, NULL, NULL, &startup, &child)) {
        fprintf(stderr, "Telegram Local: runtime launch failed (%lu)\n", GetLastError());
        return 6;
    }
    CloseHandle(child.hThread);
    DWORD code = 7;
    if (WaitForSingleObject(child.hProcess, INFINITE) == WAIT_OBJECT_0)
        GetExitCodeProcess(child.hProcess, &code);
    CloseHandle(child.hProcess);
    return (int)code;
}
