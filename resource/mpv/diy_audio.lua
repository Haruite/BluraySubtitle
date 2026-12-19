-- Compare a physical Blu-ray PID with an explicitly selected external FFmpeg stream.
local mp = require("mp")
local opts = {pid = 0, index = -1, delay = 0, disc = "", external = "", missing = ""}
require("mp.options").read_options(opts, "diy_audio")

local original, external
local function select_audio(use_external)
    local id = original
    if use_external then id = external end
    if not id then
        mp.msg.error(opts.missing)
        mp.osd_message(opts.missing)
        return
    end
    -- Only the external track uses the episode's playlist offset. Set the
    -- delay before changing aid so mpv seeks the external demuxer correctly.
    mp.set_property_number("audio-delay", use_external and opts.delay or 0)
    mp.set_property_number("aid", id)
    mp.osd_message(use_external and opts.external or opts.disc)
end

mp.add_hook("on_preloaded", 50, function()
    original, external = nil, nil
    for _, track in ipairs(mp.get_property_native("track-list", {})) do
        if track.type == "audio" then
            if track.external and track["ff-index"] == opts.index then
                external = track.id
            elseif not track.external and track["src-id"] == opts.pid and not original then
                original = track.id
            end
        end
    end
    if (opts.index >= 0 and not external) or (opts.pid > 0 and not original) then
        mp.msg.error(opts.missing)
        mp.commandv("quit", "1")
        return
    end
    select_audio(opts.index >= 0)
end)

mp.add_forced_key_binding("F8", "compare-audio", function()
    if original and external then
        select_audio(mp.get_property_number("aid") ~= external)
    end
end)
