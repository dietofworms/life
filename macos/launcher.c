// Life.app launcher.
// macOS attributes Calendar/Reminders (TCC) access to the "responsible" process. When launchd or
// LaunchServices starts this binary, it is its own responsible process, and children it spawns
// inherit that, so the Python server runs under Life.app's grant rather than Terminal's or Claude's.
// Only two fixed modes are allowed so other programs can't use this app's grant to run arbitrary code.
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef PROJECT_DIR
#error "build with -DPROJECT_DIR=\"/path/to/life\""
#endif

extern char **environ;
static pid_t child = 0;

static void forward(int sig) { if (child > 0) kill(child, sig); }

int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "authorize";  // double-click / `open` => authorize
    if (strcmp(mode, "authorize") != 0 && strcmp(mode, "http") != 0 && strcmp(mode, "selftest") != 0) {
        fprintf(stderr, "usage: Life [authorize|http|selftest]\n");
        return 64;
    }
    if (strcmp(mode, "authorize") == 0 && argc <= 1) {
        // Launched from Finder/`open`: no terminal, so log to a file.
        char path[1024];
        snprintf(path, sizeof path, "%s/Library/Logs/life", getenv("HOME"));
        mkdir(path, 0700);
        strlcat(path, "/authorize.log", sizeof path);
        int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
        if (fd >= 0) { dup2(fd, 1); dup2(fd, 2); close(fd); }
    }
    char *py = PROJECT_DIR "/.venv/bin/python";
    char *args[] = {py, "-m", "life.server", (char *)mode, NULL};
    if (chdir(PROJECT_DIR) != 0) { perror("chdir"); return 70; }
    signal(SIGTERM, forward);
    signal(SIGINT, forward);
    signal(SIGHUP, forward);
    int rc = posix_spawn(&child, py, NULL, NULL, args, environ);
    if (rc != 0) { fprintf(stderr, "spawn %s: %s\n", py, strerror(rc)); return 71; }
    int status = 0;
    while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
}
