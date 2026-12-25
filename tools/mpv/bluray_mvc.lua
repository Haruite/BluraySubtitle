-- Switch only the video track. mpv owns the clock, subtitles, chapters and audio.
local mp = require('mp')
local url = os.getenv('BLURAYSUB_MVC_URL')
if not url then return end
local options = {language = 'en'}
require('mp.options').read_options(options, 'bluray_mvc')
local titles = {}
for id in (os.getenv('BLURAYSUB_MVC_TITLES') or ''):gmatch('%d+') do titles[id] = true end
local disc = next(titles) ~= nil
local route, original, external, loaded_path
local mode, swap = '2d', false
local refresh_sub, resume_layout, resume_swap
local function publish()
    mp.set_property_native('user-data/bluray-mvc', route and {mode=mode, swap=swap, original=original} or {})
end

local function title()
    if mp.get_property_native('disc-menu-active') then return end
    local i = mp.get_property_number('current-edition')
    local edition = i and mp.get_property('edition-list/' .. i .. '/title')
    local id = edition and edition:lower():match('(%d%d%d%d%d)%.mpls')
    if not id then id = mp.get_property('path', ''):match('^bd://mpls/(%d+)') end
    if id and titles[id] then return id end
end

local function filters(layout)
    local vf, owned = {}, false
    for _, f in ipairs(mp.get_property_native('vf', {})) do
        if f.label == 'bluray-mvc' or f.label == 'bluray-mvc-layout' then
            owned = true
        else
            vf[#vf+1] = f
        end
    end
    if layout ~= '2d' then
        local output = (layout == 'tab' and 'ab' or 'sbs') .. (swap and 'r' or 'l')
        if output ~= 'sbsl' then
            vf[#vf+1] = {name='lavfi', label='bluray-mvc', params={graph='stereo3d=sbsl:' .. output}}
        end
        -- Both GPU renderers use this flag to lay out text and bitmap subtitles once per eye.
        local stereo = (layout == 'tab' and 'ab2' or 'sbs2') .. (swap and 'r' or 'l')
        vf[#vf+1] = {name='format', label='bluray-mvc-layout', params={['stereo-in']=stereo}}
    elseif not owned then
        return true
    end
    return mp.set_property_native('vf', vf)
end

local function restore(seek)
    local pos = seek and mp.get_property_number('time-pos')
    local active = external and mp.get_property_number('vid') == external
    filters('2d')
    if active and original then mp.set_property_number('vid', original) end
    if external then mp.commandv('video-remove', tostring(external)) end
    if active and pos then
        -- The internal video decoder must be ready before replaying an already visible bitmap.
        if not disc and mp.get_property_native('pause') and mp.get_property('current-tracks/sub/codec') == 'hdmv_pgs_subtitle' then
            refresh_sub = pos
        end
        mp.commandv('seek', tostring(pos), 'absolute+exact')
    end
    external, mode, swap = nil, '2d', false
    publish()
end

local function fail()
    restore(true)
    mp.osd_message(options.language == 'zh' and 'MVC 双眼解码失败，已恢复 2D' or 'MVC decoding failed. Restored 2D.')
end

local function preroll()
    -- A PGS picture can precede the random access point used for a view change.
    local property = 'file-local-options/hr-seek-demuxer-offset'
    if mp.get_property_number(property, 0) < 1.5 then mp.set_property_number(property, 1.5) end
end

local function refresh()
    if not loaded_path or mp.get_property('path') ~= loaded_path then return end
    local id = disc and title()
    if external then
        if (disc and id ~= route) or mp.get_property_number('vid') ~= external then
            if disc and id ~= route then resume_layout, resume_swap = mode, swap end
            restore(false)
        else
            return
        end
    end
    local vid = mp.get_property_number('vid')
    if not disc then
        local input = mp.get_property('video-params/stereo-in')
        local index = mp.get_property_number('current-tracks/video/ff-index')
        if index and (input == 'al' or input == 'ar') then
            id = (input == 'al' and 'l' or 'r') .. index
        end
    end
    if not vid or mp.get_property('video-format') ~= 'h264' then id = nil end
    if id and mp.get_property('current-tracks/sub/codec') == 'hdmv_pgs_subtitle' then preroll() end
    original, route = vid, id
    publish()
end

local function select_mode(layout)
    if not route or (layout ~= 'sbs' and layout ~= 'tab' and layout ~= '2d') then return end
    if layout == '2d' then
        resume_layout = nil
        restore(true)
        return
    end
    if not external then
        local pos = mp.get_property_number('time-pos')
        local fps = mp.get_property_number('container-fps')
        local w, h = mp.get_property_number('width'), mp.get_property_number('height')
        local duration = mp.get_property_number('duration')
        if not pos or not fps or not duration or not w or not h then return fail() end
        local source = url .. string.format('%s/%dx%d/%.0f/%.0f.y4m',route,w,h,fps*1e6,duration*1e3)
        local ok = mp.commandv('video-add', source, 'select', 'MVC 3D')
        local current = mp.get_property_number('vid')
        if not ok or not current or current == original then return fail() end
        external = current
        -- Synchronize the new demuxer even if the original track was already paused or far into a title.
        mp.commandv('seek', tostring(pos), 'absolute+exact')
    end
    if not filters(layout) then return fail() end
    mode = layout
    publish()
end

mp.register_script_message('mode', select_mode)
mp.register_script_message('swap', function()
    if external then swap = not swap; select_mode(mode) end
end)
-- Edition changes can report the old position until playback restarts.
local function resume()
    refresh()
    if route and resume_layout and not external then
        local layout = resume_layout
        swap, resume_layout = resume_swap, nil
        select_mode(layout)
    end
end

mp.register_event('playback-restart', function()
    if resume_layout then resume() end
    if not refresh_sub then return end
    local pos = refresh_sub
    refresh_sub = nil
    if not external and mp.get_property_native('pause') and math.abs(pos - mp.get_property_number('time-pos', -1)) < 0.1 then
        mp.commandv('seek', tostring(pos), 'absolute+exact')
    end
end)
mp.add_hook('on_preloaded', 50, function()
    if disc and title() then preroll() end
end)
mp.register_event('file-loaded', function()
    if not loaded_path then loaded_path = mp.get_property('path') end
    refresh()
end)
mp.observe_property('current-edition', 'number', refresh)
local popup
mp.observe_property('disc-menu-active', 'bool', function(_, active)
    if active then popup = route end
    refresh()
    if not active and popup and popup == route then resume() end
    if not active then popup = nil end
end)
mp.observe_property('vid', 'native', refresh)
mp.register_event('video-reconfig', refresh)
mp.register_event('end-file', function()
    refresh_sub = nil
    if external then
        if disc then resume_layout, resume_swap = mode, swap end
        filters('2d')
    end
    original, external, route, mode, swap = nil, nil, nil, '2d', false
    publish()
end)
