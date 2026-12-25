-- Load merged Blu-ray subtitles on the playlist clock, including menu-driven title changes.
local mp = require('mp')
local utils = require('mp.utils')
local options = {main = ''}
require('mp.options').read_options(options, 'bluray_subtitles')

local extensions = {ass = true, ssa = true, srt = true, sup = true}
local simplified = {chs = true, sc = true, hans = true, cn = true, gb = true, gbk = true, gb2312 = true}
local disc

local function clean(path)
    if package.config:sub(1, 1) == '\\' then path = path:gsub('\\', '/') end
    return (path:gsub('/+$', ''))
end

local function location(path)
    local url = path:match('^bd://(.*)') or path:match('^bluray://(.*)')
    local root, playlist
    if url then
        local device
        local number = url:match('^mpls/(%d+)')
        if number then
            playlist = string.format('%05d', tonumber(number))
            -- Preserve the leading slash of a Unix device path.
            device = url:match('^mpls/%d+/(.*)$')
        else
            device = url:match('^[^/]*/(.*)$')
        end
        root = device and device ~= '' and device or mp.get_property('bluray-device', '')
        if (url == 'menu' or url:match('^menu/')) and not mp.get_property('options/disc-menu') then
            -- Older mpv-lazy versions support titles but have no interactive disc menu.
            local title = options.main:match('^%d%d%d%d%d$') and ('mpls/' .. options.main) or ''
            mp.set_property('stream-open-filename', 'bd://' .. title .. url:sub(5))
        end
    elseif not path:find('://', 1, true) then
        root = clean(mp.command_native({'normalize-path', path}) or path)
        local lower = root:lower()
        local start, _, number = lower:find('/bdmv/playlist/(%d%d%d%d%d)%.mpls$')
        local index = lower:find('/bdmv/index%.bdmv$')
        if start or index then
            playlist = number
            root = root:sub(1, (start or index) - 1)
            local title = playlist and ('mpls/' .. playlist) or ''
            mp.set_property('stream-open-filename', 'bd://' .. title .. '/' .. root)
        elseif lower:match('/bdmv/movieobject%.bdmv$') then
            root = clean(utils.split_path(root))
        elseif not lower:match('%.iso$') then
            local info = utils.file_info(root)
            if not info or not info.is_dir then return end
        end
    end
    if not root or root == '' then return end
    if url then root = clean(mp.command_native({'normalize-path', root}) or root) end
    local image = root:lower():match('%.iso$') and (utils.file_info(root) or {}).is_file
    if not image and root:lower():match('/bdmv$') and not utils.file_info(utils.join_path(root, 'BDMV/PLAYLIST')) then
        root = clean(utils.split_path(root))
    end
    local folder, name = utils.split_path(root)
    if image then name = name:sub(1, -5) end
    if name == '' then return end
    local playlists = not image and utils.join_path(root, 'BDMV/PLAYLIST')
    if playlists and not url and not utils.file_info(playlists) then return end
    return {folder = folder, name = name, playlists = playlists, requested = playlist, owned = {},
            retry = image and not url and root}
end

local function priority(suffix)
    if suffix:find('简', 1, true) or suffix:find('簡', 1, true) then return 0 end
    for tag in suffix:gmatch('[a-z0-9]+') do
        if simplified[tag] then return 0 end
    end
    return 1
end

local function matches(folder, stem)
    local result = {}
    local prefix = stem:lower() .. '.'
    for _, name in ipairs(utils.readdir(folder, 'files') or {}) do
        local lower = name:lower()
        local ext = lower:match('%.([a-z]+)$')
        if extensions[ext] and lower:sub(1, #prefix) == prefix then
            local suffix = lower:sub(#prefix + 1, -#ext - 2)
            result[#result + 1] = {path = utils.join_path(folder, name), title = name, rank = priority(suffix)}
        end
    end
    table.sort(result, function(a, b)
        if a.rank ~= b.rank then return a.rank < b.rank end
        return a.title < b.title
    end)
    return result
end

local function title_id(entry)
    return entry and entry.title and entry.title:lower():match('(%d%d%d%d%d)%.mpls')
end

local function main_playlist(editions, current)
    if options.main ~= '' then return options.main end
    -- An unnumbered image sidecar has no playlist ID. Keep it away from trailers and menus.
    local best, longest = nil, -1
    for _, entry in ipairs(editions) do
        local id = title_id(entry)
        if id then
            local h, m, s = entry.title:match('(%d+):(%d%d):(%d%d%.?%d*)')
            local length = h and (tonumber(h) * 3600 + tonumber(m) * 60 + tonumber(s)) or 0
            -- Different cuts can have the same duration. Prefer the title chosen by the player in a tie.
            if length > longest or (length == longest and id == current) then best, longest = id, length end
        end
    end
    return best
end

local function candidates(id, editions)
    if disc.playlists then
        local files = matches(disc.playlists, id)
        if #files > 0 then return files end
    end
    local files = matches(disc.folder, disc.name .. '_' .. id)
    if #files == 0 and id == (main_playlist(editions, id) or disc.requested) then
        files = matches(disc.folder, disc.name)
    end
    return files
end

local function refresh()
    if not disc or not disc.ready then return end
    local editions = mp.get_property_native('edition-list', {})
    local index = mp.get_property_number('current-edition')
    local id = index and title_id(editions[index + 1]) or disc.requested
    if not id and #editions == 1 then id = title_id(editions[1]) end
    if mp.get_property_native('disc-menu-active') then id = nil end
    if id == disc.active then return end
    disc.active = id

    -- Only remove files that this script added. Leave embedded and user-added tracks alone.
    local existing = {}
    for _, track in ipairs(mp.get_property_native('track-list', {})) do
        local path = track['external-filename']
        if track.type == 'sub' and path then
            path = clean(path)
            if disc.owned[path] == track.id then
                mp.commandv('sub-remove', track.id)
            else
                existing[path] = true
            end
        end
    end
    disc.owned = {}
    if not id then return end
    local added, preferred = {}, nil
    for _, file in ipairs(candidates(id, editions)) do
        local path = clean(file.path)
        if not existing[path] and mp.commandv('sub-add', file.path, 'auto', file.title) then
            preferred = preferred or path
            added[path] = true
        end
    end
    if not preferred then return end
    for _, track in ipairs(mp.get_property_native('track-list', {})) do
        if track.type == 'sub' and track['external-filename'] then
            local path = clean(track['external-filename'])
            if added[path] then disc.owned[path] = track.id end
        end
    end
    -- Some mpv versions reopen the file on edition changes. Do not carry a numeric
    -- subtitle ID into the next title, where it may refer to a different stream.
    if disc.owned[preferred] then mp.set_property_number('file-local-options/sid', disc.owned[preferred]) end
end

mp.add_hook('on_load', 50, function()
    disc = location(mp.get_property('path', ''))
    if not disc then return end
    -- Respect explicit episode/preview files, their offsets and manual subtitle selection.
    disc.enabled = mp.get_property('options/sub-auto') ~= 'no'
        and mp.get_property('options/sid') == 'auto'
        and #mp.get_property_native('options/sub-files', {}) == 0
    if disc.enabled then mp.set_property('file-local-options/sub-auto', 'no') end
end)

mp.add_hook('on_load_fail', 50, function()
    if disc and disc.retry then
        mp.set_property('stream-open-filename', 'bd:///' .. disc.retry)
        disc.retry = nil
    end
end)

mp.register_event('file-loaded', function()
    if disc and disc.enabled and mp.get_property('file-format') == 'disc' then
        disc.ready = true
        refresh()
    end
end)
mp.observe_property('current-edition', 'number', refresh)
mp.observe_property('disc-menu-active', 'bool', refresh)
mp.register_event('end-file', function() disc = nil end)
