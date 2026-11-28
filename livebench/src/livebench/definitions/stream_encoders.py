"""The streamer's video encoders: binaries, element and library names, fixed pipelines (P10-05).

The one place these names live (spec 1.6, the rules' "vendor names stay out of shared code"):
the streamer's `encoders.py` speaks only the words `hardware`, `x264` and `vp8` and reads every
name below from here. The build packs this file byte for byte into the robot's zipapp, so it
holds literals only and imports nothing (it loads on the robot's Python 3.8).

Pipelines are argv tails (the binary is prepended by the caller from the constants above) whose
only substitutions are validated values: `{dev}` a `/dev/video<N>` path, `{w}`, `{h}`, `{fps}`,
`{sw}`, `{sh}` and `{still_hz}` ints, `{fmt}` a value of `RAW_FORMATS`, `{still_fd}` a descriptor
the parent made; a trial's `{frames}` is a constant of `TRIAL_VALUES`. Video goes to stdout,
JPEG stills to `{still_fd}`. No pipeline uses the bad plugins' H.264 parser: every H.264
encoder here writes its own access-unit delimiters and SPS and PPS before each IDR, which is
why the V4L2 stateful encoder (no delimiters) is not listed.
"""

GST_LAUNCH = "/usr/bin/gst-launch-1.0"
GST_INSPECT = "/usr/bin/gst-inspect-1.0"
AV_LAUNCH = "/usr/bin/ffmpeg"
AV_LIST = ("-hide_banner", "-encoders")  # ffmpeg's encoder list, one per line, on stdout

# Hardware H.264 elements known to write delimiters and in-band SPS/PPS (Jetson with NVENC).
HARDWARE_H264 = ("nvv4l2h264enc",)

# The probe order (1.6): the first present wins. (word, tool, element or library)
PROBE_ORDER = (
    ("hardware", "gst", "nvv4l2h264enc"),
    ("x264", "gst", "x264enc"),
    ("x264", "av", "libx264"),
    ("vp8", "av", "libvpx"),
)
# The tool words: "gst" runs GST_LAUNCH, "av" runs AV_LIST's binary AV_LAUNCH (ffmpeg); the
# streamer's code names neither tool.

# The JPEG stills' encoder per tool (the good plugins' element, ffmpeg's native encoder).
STILL_ENCODERS = {"gst": "jpegenc", "av": "mjpeg"}

# A ROS raw image's encoding: (GStreamer's raw format, ffmpeg's pixel format).
RAW_FORMATS = {
    "rgb8": ("rgb", "rgb24"), "bgr8": ("bgr", "bgr24"), "mono8": ("gray8", "gray"),
    "rgba8": ("rgba", "rgba"), "bgra8": ("bgra", "bgra"),
}  # fmt: skip

HEADS = {"gst": ("-q",), "av": ("-hide_banner", "-loglevel", "error", "-nostdin")}

# Each source ends in a tee named `t` (GStreamer) or one input (ffmpeg).
SOURCES = {
    "gst": {
        "camera": (
            "v4l2src", "device={dev}", "!", "decodebin", "!", "videoconvert", "!", "videoscale",
            "!", "videorate", "!", "video/x-raw,width={w},height={h},framerate={fps}/1", "!",
            "tee", "name=t",
        ),
        "raw": (
            "fdsrc", "fd=0", "!", "rawvideoparse", "width={w}", "height={h}", "format={fmt}",
            "framerate={fps}/1", "!", "videoconvert", "!", "tee", "name=t",
        ),
        "jpeg": (
            "fdsrc", "fd=0", "!", "image/jpeg,width={w},height={h},framerate={fps}/1", "!",
            "jpegdec", "!",
            "videoconvert", "!", "videoscale", "!", "video/x-raw,width={w},height={h}", "!",
            "tee", "name=t",
        ),
    },
    "av": {
        "camera": ("-f", "v4l2", "-i", "{dev}"),
        "raw": (
            "-f", "rawvideo", "-pix_fmt", "{fmt}", "-video_size", "{w}x{h}", "-framerate", "{fps}",
            "-i", "pipe:0",
        ),
        "jpeg": ("-f", "mjpeg", "-framerate", "{fps}", "-i", "pipe:0"),
    },
}  # fmt: skip

# The video branch per encoder: baseline, byte stream, a delimiter on every unit, SPS and PPS
# before every IDR, a key unit every `fps` frames, scaled to the asked size (at most 1280 x 720).
ENCODE = {
    "nvv4l2h264enc": (
        "t.", "!", "queue", "!", "nvvidconv", "!", "video/x-raw(memory:NVMM),format=I420", "!",
        "nvv4l2h264enc", "insert-aud=true", "insert-sps-pps=true", "iframeinterval={fps}",
        "idrinterval={fps}", "profile=0", "!", "video/x-h264,stream-format=byte-stream", "!",
        "fdsink", "fd=1", "sync=false",
    ),
    "x264enc": (
        "t.", "!", "queue", "!", "videoconvert", "!", "video/x-raw,format=I420", "!", "x264enc",
        "tune=zerolatency", "speed-preset=ultrafast", "key-int-max={fps}", "bframes=0",
        "byte-stream=true", "aud=true", "!",
        "video/x-h264,profile=constrained-baseline,stream-format=byte-stream", "!", "fdsink",
        "fd=1", "sync=false",
    ),
    "libx264": (
        "-map", "0:v", "-vf", "scale={w}:{h},fps={fps}", "-c:v", "libx264", "-profile:v",
        "baseline", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p", "-g",
        "{fps}", "-bf", "0", "-x264-params", "aud=1:repeat-headers=1", "-f", "h264", "pipe:1",
    ),
    "libvpx": (
        "-map", "0:v", "-vf", "scale={w}:{h},fps={fps}", "-c:v", "libvpx", "-deadline",
        "realtime", "-cpu-used", "8", "-lag-in-frames", "0", "-auto-alt-ref", "0", "-g", "{fps}",
        "-b:v", "1M", "-pix_fmt", "yuv420p", "-f", "ivf", "pipe:1",
    ),
}  # fmt: skip

# The trial (1.6): before an encoder is chosen it encodes `{frames}` frames of a constant test
# pattern through its own `ENCODE` branch above, by the same binary; only its exit code and its
# output (read by the stream's own splitter) are looked at. Each source ends in the tee `t`
# (GStreamer) or one input (ffmpeg's `lavfi` test source), as `SOURCES` do; no device, no file.
TRIAL_SOURCES = {
    "gst": (
        "videotestsrc", "num-buffers={frames}", "!",
        "video/x-raw,width={w},height={h},framerate={fps}/1", "!", "tee", "name=t",
    ),
    "av": ("-f", "lavfi", "-i", "testsrc=size={w}x{h}:rate={fps}", "-frames:v", "{frames}"),
}  # fmt: skip
TRIAL_VALUES = {"w": 320, "h": 240, "fps": 10, "frames": 5}

# The JPEG still branch per tool: at most `{still_hz}` a second, at `{sw}` x `{sh}`.
STILLS = {
    "gst": (
        "t.", "!", "queue", "leaky=downstream", "max-size-buffers=2", "!", "videorate",
        "drop-only=true", "max-rate={still_hz}", "!", "videoscale", "!", "videoconvert", "!",
        "video/x-raw,width={sw},height={sh},format=I420", "!", "jpegenc", "!", "fdsink",
        "fd={still_fd}", "sync=false",
    ),
    "av": (
        "-map", "0:v", "-vf", "fps={still_hz},scale={sw}:{sh}", "-c:v", "mjpeg", "-pix_fmt",
        "yuvj420p", "-q:v", "5", "-f", "image2pipe", "pipe:{still_fd}",
    ),
}  # fmt: skip
