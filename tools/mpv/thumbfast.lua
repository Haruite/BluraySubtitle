-- thumbfast.lua
--
-- High-performance on-the-fly thumbnailer
--
-- Built for easy integration in third-party UIs.

--[[
This Source Code Form is subject to the terms of the Mozilla Public
License, v. 2.0. If a copy of the MPL was not distributed with this
file, You can obtain one at https://mozilla.org/MPL/2.0/.
]]

-- Adapted from https://github.com/po5/thumbfast/tree/330d25ff55c749046051370a2afe5cd045e8f9fe
-- BluraySubtitle uses a title-specific input, a numeric seek mailbox and the bundled mpv.

local mp = require "mp"
local utils = require "mp.utils"
local options = {
    thumbnail = "", max_height = 320, max_width = 320, scale_factor = 1,
    tone_mapping = "auto", overlay_id = 42, spawn_first = false,
    quit_after_inactivity = 30, network = false, audio = false,
    hwdec = false, mpv_path = "mpv", worker = "",
}
require("mp.options").read_options(options, "thumbfast")

-- The same Lua file runs in the paused preview player. Only the latest position matters.
-- This also works without a shell, socat, a public IPC socket or platform-specific FFI.
if options.worker ~= "" then
    local previous, missing = nil, 0
    local function poll()
        local f = io.open(options.worker, "rb")
        if not f then
            missing = missing + 1
            if missing > 10 then mp.commandv("quit") end
            return
        end
        missing = 0
        local value = f:read(64)
        f:close()
        if not value or value == previous then return end
        local kind, time = value:match("^([KE])(%d+%.%d+)\n$")
        if not time then return end
        previous = value
        mp.commandv("seek", time, kind == "K" and "absolute+keyframes" or "absolute+exact")
    end
    mp.register_event("file-loaded", function() mp.add_periodic_timer(0.035, poll) end)
    return
end

local script = debug.getinfo(1, "S").source:sub(2)
local platform = mp.get_property("platform")
local mpv_path = os.getenv("BLURAYSUB_MPV_EXECUTABLE") or options.mpv_path
if mpv_path == "mpv" and platform == "windows" then
    mpv_path = mp.get_property_native("user-data/frontend/process-path") or mpv_path
end
local directory = os.getenv("BLURAYSUB_THUMB_DIR") or os.getenv("TMPDIR") or os.getenv("TEMP") or "/tmp"
local prefix = options.thumbnail ~= "" and options.thumbnail or utils.join_path(directory, "thumbfast")
prefix = prefix .. "-" .. utils.getpid() .. "-" .. math.floor(mp.get_time() * 1000000)
local scale = math.max(1, math.floor(options.scale_factor))

local function get(name)
    return mp.get_property_native(name)
end

-- The main player may have reached a different title through BD-J, HDMV or the
-- edition picker. Reopening bd://menu would start navigation again in another JVM.
local function disc_input(path, opened)
    local url = opened:match("^bd://(.*)") or opened:match("^bluray://(.*)")
        or path:match("^bd://(.*)") or path:match("^bluray://(.*)")
    if not url and (get("file-format") ~= "disc" or path:find("://", 1, true)) then return false end
    if get("disc-menu-active") then return end
    local edition = get("current-edition")
    local label = edition and mp.get_property("edition-list/" .. edition .. "/title", "") or ""
    local id = label:lower():match("(%d%d%d%d%d)%.mpls")
    if not id and url and not edition then id = url:match("^mpls/(%d+)") end
    if not id then return end
    local device
    if url then
        if url:match("^mpls/") then
            device = url:match("^mpls/%d+/(.+)$")
        else
            device = url:match("^[^/]*/(.+)$")
        end
        device = device or mp.get_property("bluray-device", "")
    else
        device = path:gsub("\\", "/"):gsub("/+$", "")
        local at = device:lower():find("/bdmv/index%.bdmv$") or device:lower():find("/bdmv/movieobject%.bdmv$")
            or device:lower():find("/bdmv/playlist/%d+%.mpls$") or device:lower():find("/bdmv$")
        if at then device = device:sub(1, at - 1) end
    end
    if device == "" then return end
    return "bd://mpls/" .. id .. "/" .. device
end

local filters = {["hflip"]=true, ["vflip"]=true, ["lavfi-crop"]=true, ["crop"]=true}
local tone_mappings = {clip=true, linear=true, gamma=true, reinhard=true, hable=true, mobius=true}
local function video_filters(width, height, hdr)
    local vf = {}
    local crop = mp.get_property("video-crop", "")
    if crop ~= "" then
        vf[#vf+1] = "lavfi-crop=" .. crop:gsub("(%d*)x?(%d*)%+(%d+)%+(%d+)", "w=%1:h=%2:x=%3:y=%4")
    end
    for _, filter in ipairs(get("vf") or {}) do
        if filters[filter.name] and filter.enabled ~= false then
            local args = {}
            for name, value in pairs(filter.params or {}) do args[#args+1] = name .. "=" .. value end
            table.sort(args)
            vf[#vf+1] = filter.name .. (#args > 0 and "=" .. table.concat(args, ":") or "")
        end
    end
    local resize = "scale=w=" .. width .. ":h=" .. height
    if hdr then
        local mapping = options.tone_mapping == "auto" and get("tone-mapping") or options.tone_mapping
        -- The bundled FFmpeg has swscale but may lack zscale.
        vf[#vf+1] = resize .. ":out_transfer=linear"
        vf[#vf+1] = "format=gbrpf32le"
        vf[#vf+1] = "tonemap=" .. (tone_mappings[mapping] and mapping or "hable")
        resize = resize .. ":out_primaries=bt709:out_transfer=bt709:out_color_matrix=bt709"
    end
    vf[#vf+1] = resize
    vf[#vf+1] = "format=bgra"
    return table.concat(vf, ",")
end

local function input()
    local path, video, track = get("path"), get("video-out-params"), get("current-tracks/video")
    if not path or not video or not track or not get("seekable") or not video.dw or not video.dh then return end
    if path == "-" or path == "/dev/stdin" or path:match("^fdclose://") or path:match("^fd://") then return end
    if track.image and not (track.albumart and options.audio) then return end
    local opened = get("stream-open-filename") or path
    local disc = disc_input(path, opened)
    if disc == nil then return end
    local angle, edition = nil, get("edition")
    if disc then
        angle = mp.get_property_number("bluray-angle", 1)
        path, edition = disc, nil
    elseif get("demuxer-via-network") then
        if not options.network and path ~= os.getenv("BLURAYSUB_THUMB_STREAM") then return end
        path = opened
    end

    -- The temporary MVC track exists only in the parent. Preview the original eye.
    local mvc = get("user-data/bluray-mvc") or {}
    local stereo = mvc.mode == "sbs" or mvc.mode == "tab"
    local vid = stereo and mvc.original or track.id
    if track.external and not stereo then return end
    local w, h = video.dw, video.dh
    if mvc.mode == "sbs" then w = w / 2 elseif mvc.mode == "tab" then h = h / 2 end
    if w <= 0 or h <= 0 then return end
    local ratio = math.min(options.max_width / w, options.max_height / h) * (get("display-hidpi-scale") or 1)
    local width = math.max(2, math.floor(w * ratio / 2 + 0.5) * 2)
    local height = math.max(2, math.floor(h * ratio / 2 + 0.5) * 2)
    local rotate = mp.get_property_number("video-rotate", 0)
    local args = {path = path, angle = angle, vid = disc and "auto" or vid,
                  edition = edition, width = width, height = height, rotate = rotate,
                  large = w * h > 1920 * 1080}
    if (video.rotate or 0) % 180 == 90 then
        args.width, args.height = height, width
    end
    local transfer = mp.get_property("video-params/gamma")
    local hdr = options.tone_mapping ~= "no" and (transfer == "pq" or transfer == "hlg")
    args.vf = video_filters(width, height, hdr)
    if hdr then args.fallback = video_filters(width, height, false) end
    return args
end

local source, worker, wanted, x, y, script_name
local loaded, dirty, serial = false, false, 0
local seek_timer, exact_timer, idle_timer, file_timer

local function info()
    local data = {width = source and source.width * scale or 0, height = source and source.height * scale or 0,
        disabled = not source, available = true, scale_factor = scale, overlay_id = options.overlay_id,
        thumbnail = worker and worker.file or prefix}
    mp.commandv("script-message", "thumbfast-info", utils.format_json(data))
end

local function draw()
    if not worker or not worker.ready or not wanted then return end
    local w, h = source.width, source.height
    if x and y then
        mp.command_native_async({"overlay-add", options.overlay_id, x, y, worker.file .. ".bgra",
            0, "bgra", w, h, 4*w, scale*w, scale*h}, function() end)
    elseif script_name then
        local data = {width=w, height=h, scale_factor=scale, thumbnail=worker.file, overlay_id=options.overlay_id}
        mp.commandv("script-message-to", script_name, "thumbfast-render", utils.format_json(data))
    end
end

local function cleanup(job)
    for _, suffix in ipairs({"", ".tmp", ".bgra", ".seek"}) do os.remove(job.file .. suffix) end
end

local function clear()
    seek_timer:kill()
    exact_timer:kill()
    file_timer:kill()
    if wanted and not script_name then mp.commandv("overlay-remove", options.overlay_id) end
    wanted, x, y, script_name = nil, nil, nil, nil
    if options.quit_after_inactivity > 0 and worker then
        idle_timer:kill()
        idle_timer:resume()
    end
end

local function stop()
    clear()
    idle_timer:kill()
    if worker then
        local old = worker
        worker = nil
        mp.abort_async_command(old.handle)
        cleanup(old)
    end
end

idle_timer = mp.add_timeout(options.quit_after_inactivity, stop)
idle_timer:kill()

file_timer = mp.add_periodic_timer(1/60, function()
    if not worker then return end
    local name = worker.file
    local stat = utils.file_info(name)
    if not stat or stat.size ~= source.width * source.height * 4 then return end
    -- image2 publishes complete frames atomically. Never overwrite the file being read by overlay-add.
    if platform == "windows" then os.remove(name .. ".bgra") end
    if os.rename(name, name .. ".bgra") then
        -- For UHD, display the first keyframe while the player decodes the exact frame.
        if not worker.ready and wanted and wanted == worker.initial then
            exact_timer:kill()
            exact_timer:resume()
        end
        worker.ready = true
        draw()
    end
end)
file_timer:kill()

local function spawn(time, fallback)
    serial = serial + 1
    local job = {file=prefix .. "-" .. serial, initial=source.large and time}
    local command = job.file .. ".seek"
    local f = io.open(command, "wb")
    if not f then mp.msg.error("Could not create thumbnail control file"); return end
    f:close()

    local args = {
        mpv_path, "--no-config", "--no-terminal", "--pause", "--keep-open=always",
        "--load-scripts=no", "--osc=no", "--ytdl=no", "--load-stats-overlay=no",
        "--load-auto-profiles=no", "--no-sub", "--no-audio", "--no-resume-playback",
        "--no-save-position-on-quit", "--vid=" .. source.vid, "--start=" .. time,
        source.large and "--hr-seek=no" or "--hr-seek=yes",
        -- A single UHD keyframe can exceed thumbfast's original 128 KiB demuxer limit.
        "--demuxer-readahead-secs=0", source.large and "--vd-lavc-threads=4" or "--vd-lavc-threads=2",
        "--hwdec=" .. (options.hwdec and "auto" or "no"), "--vf=" .. (fallback and source.fallback or source.vf),
        "--sws-scaler=fast-bilinear", "--video-rotate=" .. source.rotate,
        "--ovc=rawvideo", "--of=image2", "--ofopts=update=1,atomic_writing=1", "--o=" .. job.file,
        "--script-opts-append=thumbfast-worker=" .. command, "--script=" .. script
    }
    if source.angle then args[#args+1] = "--bluray-angle=" .. source.angle end
    if type(source.edition) == "number" then args[#args+1] = "--edition=" .. source.edition end
    if get("media-controls") ~= nil then args[#args+1] = "--media-controls=no" end
    if get("macos-app-activation-policy") then args[#args+1] = "--macos-app-activation-policy=prohibited" end
    args[#args+1] = "--"
    args[#args+1] = source.path
    worker = job
    job.handle = mp.command_native_async({name="subprocess", playback_only=true, args=args},
        function(success, result)
            if worker == job then
                worker = nil
                local failed = not success or result.status ~= 0
                if failed and not job.ready and source.fallback and not fallback and wanted then
                    -- Older FFmpeg builds may not implement swscale's transfer options.
                    mp.msg.warn("Retrying thumbnail without HDR tone mapping")
                    spawn(wanted, true)
                else
                    clear()
                    if failed then mp.msg.warn("Thumbnail worker failed") end
                end
            end
            cleanup(job)
        end)
    info()
end

local function seek(kind)
    if not wanted then return end
    if not worker then
        spawn(wanted)
    else
        local f = io.open(worker.file .. ".seek", "wb")
        if f then
            f:write(string.format("%s%.6f\n", kind, wanted))
            f:close()
        end
    end
end

-- Coalesce mouse movement and settle on the exact picture when the pointer stops.
seek_timer = mp.add_timeout(0.05, function() seek("K") end)
exact_timer = mp.add_timeout(0.16, function() seek("E") end)
seek_timer:kill()
exact_timer:kill()

local function thumb(time, r_x, r_y, script_name_arg)
    time = tonumber(time)
    if not source or not time then return end
    idle_timer:kill()
    local length = mp.get_property_number("duration", 0)
    if length > 0 then time = math.min(time, length - 1 / mp.get_property_number("container-fps", 24)) end
    time = math.max(0, time)
    local nx = tonumber(r_x) and math.floor(r_x + 0.5)
    local ny = tonumber(r_y) and math.floor(r_y + 0.5)
    if x ~= nx or y ~= ny or script_name ~= script_name_arg then
        x, y, script_name = nx, ny, script_name_arg
        draw()
    end
    if time == wanted then return end
    wanted = time
    if not worker then
        spawn(time)
    else
        if not seek_timer:is_enabled() then seek_timer:resume() end
        exact_timer:kill()
        exact_timer:resume()
    end
    if worker and not file_timer:is_enabled() then file_timer:resume() end
end

local function refresh()
    if not dirty then return end
    dirty = false
    local current = loaded and input() or nil
    if current and source and current.path == source.path and current.edition == source.edition
        and current.vid == source.vid and current.angle == source.angle and current.rotate == source.rotate
        and current.width == source.width and current.height == source.height
        and current.large == source.large and current.vf == source.vf then return end
    stop()
    source = current
    info()
    if source and options.spawn_first then
        spawn(mp.get_property_number("time-pos", 0))
        clear()
    end
end

for _, key in ipairs({"path", "stream-open-filename", "file-format", "vid", "edition", "current-edition",
    "disc-menu-active", "bluray-angle", "current-tracks/video", "user-data/bluray-mvc", "seekable",
    "display-hidpi-scale", "video-out-params", "video-params", "vf", "tone-mapping", "video-rotate",
    "video-crop", "demuxer-via-network"}) do
    mp.observe_property(key, "none", function() dirty = true end)
end
mp.register_event("file-loaded", function() loaded, dirty = true, true end)
mp.register_event("playback-restart", function() dirty = true end)
mp.register_event("end-file", function() loaded, dirty = false, true; refresh() end)
mp.register_event("shutdown", stop)
mp.register_script_message("thumb", thumb)
mp.register_script_message("clear", clear)
mp.register_idle(refresh)
