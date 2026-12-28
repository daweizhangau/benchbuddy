/* Runs the project's Python inside this app's own process.
 *
 * macOS gives Bluetooth permission to an app, by its bundle. Starting a
 * separate python program would make that program ask, and python has no text
 * for the question, so macOS would stop it. PYTHON is the one that
 * build_app.sh was given.
 */
#include <Python.h>
#include <stdlib.h>
#include <unistd.h>

int main(int argc, char **argv) {
    char *gui[] = {argv[0], "gui"};
    /* Only true when macOS started the app; from a shell the terminal is asked. */
    if (getppid() == 1) setenv("BENCHBUDDY_APP", "1", 1);
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    config.parse_argv = 0;
    PyStatus s = PyConfig_SetBytesString(&config, &config.program_name, PYTHON);
    if (!PyStatus_Exception(s)) s = PyConfig_SetString(&config, &config.run_module, L"benchbuddy");
    if (!PyStatus_Exception(s)) s = PyConfig_SetBytesArgv(&config, argc > 1 ? argc : 2, argc > 1 ? argv : gui);
    if (!PyStatus_Exception(s)) s = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(s)) Py_ExitStatusException(s);
    return Py_RunMain();
}
