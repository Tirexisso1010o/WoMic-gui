/*
 * libwomic_redirect.so - let the WO Mic client write into PipeWire/PulseAudio
 * without the snd-aloop kernel module.
 *
 * The client is closed source and opens the ALSA device "hw:CARD=Loopback,..."
 * (and "plughw:CARD=Loopback,..."), so without the loopback module it refuses
 * to start.  alsa-lib cannot redirect that name: the string's arguments become
 * config fields ("card", "dev", "subdev") that every PCM plugin rejects with
 * "Unknown field card" - measured, not assumed.
 *
 * So we interpose the one call that matters: snd_pcm_open().  When
 * WOMIC_ALSA_REDIRECT is set, any PCM name mentioning CARD=Loopback is opened
 * as that PCM instead - a config-defined alias of PipeWire's or PulseAudio's
 * ALSA plugin, which feeds a null sink whose monitor is the virtual microphone.
 *
 * Build:
 *   gcc -shared -fPIC -O2 -o libwomic_redirect.so alsa_redirect.c \
 *       -ldl -Wl,--version-script=alsa_redirect.map
 * Use:
 *   WOMIC_ALSA_REDIRECT=womic_gui_redirect LD_PRELOAD=.../libwomic_redirect.so \
 *       ./micclient -t Wifi 192.168.1.42
 * Debug:
 *   WOMIC_REDIRECT_DEBUG=1  -> prints each rewritten name to stderr
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void snd_pcm_t;

static int (*next_snd_pcm_open)(snd_pcm_t **pcm, const char *name, int stream,
                                int mode);

static int names_the_loopback(const char *name)
{
    return name != NULL && strstr(name, "CARD=Loopback") != NULL;
}

static const char *redirect_target(void)
{
    const char *target = getenv("WOMIC_ALSA_REDIRECT");
    return (target && *target) ? target : NULL;
}

int womic_redirect_snd_pcm_open(snd_pcm_t **pcm, const char *name, int stream,
                                int mode)
{
    const char *target = redirect_target();

    if (target && names_the_loopback(name)) {
        if (getenv("WOMIC_REDIRECT_DEBUG"))
            fprintf(stderr, "[womic-gui] redirecting %s -> %s\n", name, target);
        name = target;
    }
    if (next_snd_pcm_open == NULL)
        next_snd_pcm_open = dlsym(RTLD_NEXT, "snd_pcm_open");
    if (next_snd_pcm_open == NULL)
        return -38; /* -ENOSYS */
    return next_snd_pcm_open(pcm, name, stream, mode);
}

/* The client references snd_pcm_open@ALSA_0.9 (versioned), so export it as
 * exactly that: the alias below plus alsa_redirect.map. */
__asm__(".symver womic_redirect_snd_pcm_open, snd_pcm_open@ALSA_0.9");
