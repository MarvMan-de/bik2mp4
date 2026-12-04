/*
 * bink2dump.c - Minimal Win64 Bink 2 frame decoder harness for bik2mp4.
 *
 * Dynamically loads a user-supplied bink2w64.dll via LoadLibraryA, decodes
 * every frame of a Bink 2 (.bik / .bk2) video to raw 32-bit BGRA pixels, and
 * writes the raw frame stream to stdout so ffmpeg can encode it directly into
 * MP4/H.264 without intermediate files.
 *
 * Usage:
 *   bink2dump.exe <dll_path> <input_file> [--info]
 *   bink2dump.exe <input_file> [--info]   (loads "bink2w64.dll" from DLL search path)
 *
 * Protocol on stderr:
 *   INFO <width> <height> <frames> <fps_num> <fps_den>
 *   PROGRESS <current_frame> <total_frames>
 *   DONE <total_frames>
 *   ERROR <message>
 *
 * Build (Linux/macOS cross-compile with MinGW-w64):
 *   x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -o bink2dump.exe bink2dump.c
 *
 * Build (Windows MinGW-w64):
 *   gcc -O2 -Wall -Wextra -o bink2dump.exe bink2dump.c
 */

#include <windows.h>
#include <fcntl.h>
#include <io.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void* (*BinkOpen_t)(const char*, unsigned int);
typedef void  (*BinkClose_t)(void*);
typedef const char* (*BinkGetError_t)(void);
typedef void  (*BinkGetSummary_t)(void*, unsigned int*);
typedef int   (*BinkDoFrame_t)(void*);
typedef int   (*BinkCopyToBuffer_t)(void*, void*, int, unsigned int, unsigned int, unsigned int, unsigned int);
typedef void  (*BinkNextFrame_t)(void*);

/*
 * BINKSURFACE32 (3) outputs 32-bit little-endian BGRA pixels, matching
 * ffmpeg's `-pix_fmt bgra`. Note that BINKSURFACE32R (12) swaps R and B
 * channels (RGBA) and would cause color inversion when piped as bgra.
 */
#define BINKSURFACE32 3u

static void print_usage(void) {
    fprintf(stderr, "Usage: bink2dump.exe [<dll_path>] <input_file> [--info]\n");
}

int main(int argc, char** argv) {
    const char* dll_path = "bink2w64.dll";
    const char* input_path = NULL;
    int info_only = 0;

    /* Parse positional arguments and optional --info flag */
    const char* pos[2] = {NULL, NULL};
    int pos_count = 0;
    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--info") == 0) {
            info_only = 1;
        } else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            print_usage();
            return 0;
        } else if (pos_count < 2) {
            pos[pos_count++] = argv[i];
        } else {
            fprintf(stderr, "ERROR Too many arguments\n");
            print_usage();
            return 1;
        }
    }

    if (pos_count == 1) {
        input_path = pos[0];
    } else if (pos_count == 2) {
        dll_path = pos[0];
        input_path = pos[1];
    } else {
        print_usage();
        return 1;
    }

    HMODULE lib = LoadLibraryA(dll_path);
    if (!lib) {
        fprintf(stderr, "ERROR LoadLibraryA failed for '%s' (win32 error %lu)\n",
                dll_path, (unsigned long)GetLastError());
        return 10;
    }

    BinkOpen_t         fn_open     = (BinkOpen_t)(void*)GetProcAddress(lib, "BinkOpen");
    BinkClose_t        fn_close    = (BinkClose_t)(void*)GetProcAddress(lib, "BinkClose");
    BinkGetError_t     fn_error    = (BinkGetError_t)(void*)GetProcAddress(lib, "BinkGetError");
    BinkGetSummary_t   fn_summary  = (BinkGetSummary_t)(void*)GetProcAddress(lib, "BinkGetSummary");
    BinkDoFrame_t      fn_do_frame = (BinkDoFrame_t)(void*)GetProcAddress(lib, "BinkDoFrame");
    BinkCopyToBuffer_t fn_copy     = (BinkCopyToBuffer_t)(void*)GetProcAddress(lib, "BinkCopyToBuffer");
    BinkNextFrame_t    fn_next     = (BinkNextFrame_t)(void*)GetProcAddress(lib, "BinkNextFrame");

    if (!fn_open || !fn_summary || !fn_do_frame || !fn_copy || !fn_next) {
        fprintf(stderr, "ERROR Required Bink2 exports missing in '%s'\n", dll_path);
        FreeLibrary(lib);
        return 11;
    }

    void* handle = fn_open(input_path, 0u);
    if (!handle) {
        const char* err = fn_error ? fn_error() : "unknown error";
        fprintf(stderr, "ERROR BinkOpen failed for '%s': %s\n",
                input_path, err ? err : "unknown error");
        FreeLibrary(lib);
        return 2;
    }

    /*
     * BINKSUMMARY layout (32-bit fields):
     *   s[10] = Width
     *   s[11] = Height
     *   s[13] = FrameRate
     *   s[14] = FrameRateDiv
     *   s[18] = TotalFrames
     */
    unsigned int summary[64];
    memset(summary, 0, sizeof(summary));
    fn_summary(handle, summary);

    unsigned int width   = summary[10];
    unsigned int height  = summary[11];
    unsigned int fps_num = summary[13];
    unsigned int fps_den = summary[14];
    unsigned int frames  = summary[18];

    if (width == 0 || height == 0 || frames == 0 || width > 16384 || height > 16384) {
        fprintf(stderr, "ERROR Invalid video dimensions/frames from BinkGetSummary: %ux%u (%u frames)\n",
                width, height, frames);
        if (fn_close) fn_close(handle);
        FreeLibrary(lib);
        return 12;
    }

    if (fps_den == 0) {
        fps_den = 1;
    }

    fprintf(stderr, "INFO %u %u %u %u %u\n", width, height, frames, fps_num, fps_den);
    fflush(stderr);

    if (info_only) {
        if (fn_close) fn_close(handle);
        FreeLibrary(lib);
        return 0;
    }

    if (_setmode(_fileno(stdout), _O_BINARY) == -1) {
        fprintf(stderr, "ERROR Failed to switch stdout to binary mode\n");
        if (fn_close) fn_close(handle);
        FreeLibrary(lib);
        return 13;
    }

    size_t stride = (size_t)width * 4u;
    size_t frame_bytes = stride * (size_t)height;
    unsigned char* buf = (unsigned char*)calloc(1, frame_bytes);
    if (!buf) {
        fprintf(stderr, "ERROR Out of memory allocating %zu bytes for frame buffer\n", frame_bytes);
        if (fn_close) fn_close(handle);
        FreeLibrary(lib);
        return 14;
    }

    int rc = 0;
    for (unsigned int i = 0; i < frames; i++) {
        fn_do_frame(handle);
        if (fn_copy(handle, buf, (int)stride, height, 0u, 0u, BINKSURFACE32) != 0) {
            fprintf(stderr, "ERROR BinkCopyToBuffer failed at frame %u\n", i);
            rc = 3;
            break;
        }
        if (fwrite(buf, 1, frame_bytes, stdout) != frame_bytes) {
            fprintf(stderr, "ERROR stdout write failed at frame %u\n", i);
            rc = 4;
            break;
        }
        if (((i + 1u) % 10u) == 0u || (i + 1u) == frames) {
            fprintf(stderr, "PROGRESS %u %u\n", i + 1u, frames);
            fflush(stderr);
        }
        if (i + 1u < frames) {
            fn_next(handle);
        }
    }

    fflush(stdout);
    free(buf);
    if (fn_close) fn_close(handle);
    FreeLibrary(lib);

    if (rc == 0) {
        fprintf(stderr, "DONE %u\n", frames);
        fflush(stderr);
    }
    return rc;
}
