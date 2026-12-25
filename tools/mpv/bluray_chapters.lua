-- Load PotPlayer bookmarks, Matroska XML or FFmetadata for the current playlist entry.
local mp = require('mp')
local utils = require('mp.utils')
local pending

local function open_sidecar(path)
    local info = utils.file_info(path)
    if info and info.is_file then return io.open(path, 'rb') end
end

-- LuaJIT has no standard utf8 library.
local function utf8_char(n)
    local char, floor = string.char, math.floor
    if n < 0x80 then return char(n) end
    local last = 0x80 + n % 64
    if n < 0x800 then return char(0xc0 + floor(n / 64), last) end
    local middle = 0x80 + floor(n / 64) % 64
    if n < 0x10000 then return char(0xe0 + floor(n / 4096), middle, last) end
    return char(0xf0 + floor(n / 262144), 0x80 + floor(n / 4096) % 64, middle, last)
end

local function wide_line(file)
    -- Read aligned UTF-16LE units: a newline byte can also occur inside a title.
    local text, high, in_title = {}, nil, false
    while true do
        local unit = file:read(2)
        if not unit then
            if #text == 0 then return nil end
            break
        end
        if #unit ~= 2 then return nil end
        local n = unit:byte(1) + unit:byte(2) * 256
        if n == 10 then break end
        if n == 42 then
            if in_title then
                -- The optional thumbnail is ASCII hex stored as wide characters.
                -- Lua's line reader cannot reliably skip embedded NULs.
                while true do
                    local block = file:read(8192)
                    if not block then break end
                    local _, last = block:find('\n\0', 1, true)
                    if last then
                        file:seek('cur', last - #block)
                        break
                    end
                end
                break
            end
            in_title = true
        end
        if high then
            if n < 0xdc00 or n > 0xdfff then return nil end
            n = 0x10000 + (high - 0xd800) * 1024 + n - 0xdc00
            high = nil
        end
        if n >= 0xd800 and n <= 0xdbff then
            high = n
        elseif n >= 0xdc00 and n <= 0xdfff then
            return nil
        else
            text[#text + 1] = utf8_char(n)
        end
    end
    return table.concat(text)
end

local function read_bookmarks(file)
    local prefix = file:read(2)
    local wide = prefix == '\255\254' or prefix == '[\0'
    if not wide and prefix ~= '[B' and prefix ~= '\239\187' then return end
    if prefix ~= '\255\254' then file:seek('set', 0) end
    local next_line = wide and wide_line or function(f) return f:read('*l') end
    local header = next_line(file)
    if not header or not header:gsub('^\239\187\191', ''):match('^%[Bookmark%]%s*$') then return end
    local entries, seen = {}, {}
    for line in next_line, file do
        if line:match('^%s*%[') then break end
        local stamp, title = line:match('^%s*%d+%s*=%s*(%d+)%*([^*\r\n]*)')
        local ms = tonumber(stamp)
        if ms and ms < math.huge and not seen[ms] then
            entries[#entries + 1] = {time = ms / 1000, title = title}
            seen[ms] = true
        end
    end
    if #entries == 0 then return end
    table.sort(entries, function(a, b) return a.time < b.time end)
    return entries
end

local entities = {amp = '&', lt = '<', gt = '>', apos = "'", quot = '"'}
local function xml_text(text)
    return (text:gsub('&([#%w]+);', function(key)
        if entities[key] then return entities[key] end
        local decimal = key:match('^#(%d+)$')
        local hex = key:match('^#x(%x+)$')
        local n = decimal and tonumber(decimal) or hex and tonumber(hex, 16)
        if n and n > 0 and n <= 0x10ffff and (n < 0xd800 or n > 0xdfff) then return utf8_char(n) end
    end))
end

local function chapter_time(value)
    local h, m, s, fraction = value:match('^(%d+):(%d%d):(%d%d)(.*)$')
    if not h or tonumber(m) >= 60 or tonumber(s) >= 60 then return end
    if fraction ~= '' and not fraction:match('^%.%d+$') then return end
    local seconds = tonumber(h) * 3600 + tonumber(m) * 60 + tonumber(s .. fraction)
    if seconds < math.huge then return seconds end
end

-- Read Matroska chapter fields only. Never fetch a DTD or expand user-defined entities.
local function read_xml(file)
    -- A plain .xml sidecar can also be a large, unrelated comment or metadata file.
    local header = file:read(4096)
    if not header then return end
    header = header:gsub('^\239\187\191', '')
    local root_name = header:gsub('^%s*<%?xml.-%?>', ''):match('^%s*<([%w_:.-]+)')
    if root_name and root_name ~= 'Chapters' then return end
    local xml = header .. file:read('*a')
    local stack, root, pos = {}, nil, 1
    while pos <= #xml do
        local first = xml:find('<', pos, true) or #xml + 1
        local node = stack[#stack]
        local text = xml:sub(pos, first - 1)
        if text:find('%S') then
            if not node then return end
            node.text = node.text .. xml_text(text)
        end
        if first > #xml then break end
        local prefix = xml:sub(first, first + 8)
        if prefix:sub(1, 4) == '<!--' or prefix == '<![CDATA[' then
            local cdata = prefix == '<![CDATA['
            local last = xml:find(cdata and ']]>' or '-->', first + (cdata and 9 or 4), true)
            if not last then return end
            if cdata then
                if not node then return end
                node.text = node.text .. xml:sub(first + 9, last - 1)
            end
            pos = last + 3
        else
            local last = xml:find('>', first + 1, true)
            if not last then return end
            local tag = xml:sub(first + 1, last - 1)
            pos = last + 1
            if tag:sub(1, 1) == '/' then
                if not node or tag:match('^/([%w_:.-]+)%s*$') ~= node.name then return end
                stack[#stack] = nil
                local parent = stack[#stack]
                local value = node.text:match('^%s*(.-)%s*$')
                if node.name == 'ChapterTimeStart' then
                    parent.time = chapter_time(value)
                elseif node.name == 'ChapterString' and value ~= '' then
                    parent.title = node.text
                elseif node.name == 'ChapterDisplay' then
                    parent.title = parent.title or node.title
                elseif node.name == 'EditionFlagDefault' then
                    parent.default = value == '1'
                elseif node.name == 'EditionFlagHidden' or node.name == 'ChapterFlagHidden' then
                    parent.hidden = value == '1'
                elseif node.name == 'ChapterFlagEnabled' then
                    parent.disabled = value == '0'
                end
            elseif not tag:match('^%?') and not tag:match('^!DOCTYPE%s+Chapters%s') then
                local name = tag:match('^([%w_:.-]+)')
                if not name then return end
                local item = {name = name, text = ''}
                if not node then
                    if root or name ~= 'Chapters' then return end
                    root = item
                elseif name == 'EditionEntry' or name == 'ChapterAtom' then
                    node[#node + 1] = item
                end
                if tag:sub(-1) ~= '/' then stack[#stack + 1] = item end
            end
        end
    end
    if not root or #stack > 0 then return end

    -- mpv exposes one flat list. Prefer the default visible edition and the
    -- first display name, retaining the parent title at coincident starts.
    local selected
    for _, edition in ipairs(root) do
        if edition.name == 'EditionEntry' and not edition.hidden and #edition > 0 then
            selected = selected or edition
            if edition.default then
                selected = edition
                break
            end
        end
    end
    if not selected then return end
    local entries, seen = {}, {}
    local function collect(parent)
        for _, atom in ipairs(parent) do
            if atom.name == 'ChapterAtom' and not atom.disabled then
                if atom.time and not atom.hidden and not seen[atom.time] then
                    entries[#entries + 1] = {time = atom.time, title = atom.title or ''}
                    seen[atom.time] = true
                end
                collect(atom)
            end
        end
    end
    collect(selected)
    if #entries == 0 then return end
    table.sort(entries, function(a, b) return a.time < b.time end)
    return entries
end

mp.add_hook('on_load', 50, function()
    pending = nil
    if not mp.get_property_bool('options/autoload-files', true)
        or mp.get_property('options/chapters-file', '') ~= '' then return end

    local path = mp.get_property('path', '')
    if path == '-' or path:find('://', 1, true) then return end
    local stem = path:match('^(.*)%.[^./\\]+$')
    if not stem then return end

    for _, suffix in ipairs({'.pbf', '.chapters.xml', '.xml'}) do
        local file = open_sidecar(stem .. suffix)
        if file then
            local reader = suffix == '.pbf' and read_bookmarks or read_xml
            local ok, entries = pcall(reader, file)
            file:close()
            if ok and entries then
                pending = entries
                return
            end
        end
    end
    for _, suffix in ipairs({'.chapters.ffmetadata', '.ffmetadata'}) do
        local candidate = stem .. suffix
        local file = open_sidecar(candidate)
        if file then
            local header = file:read(12)
            file:close()
            if header == ';FFMETADATA1' then
                mp.set_property('file-local-options/chapters-file', candidate)
                return
            end
        end
    end
end)

-- Wait for the demuxer to populate the embedded chapter list before replacing it.
mp.add_hook('on_preloaded', 50, function()
    local entries = pending
    pending = nil
    if entries and mp.get_property('options/chapters-file', '') == '' then
        mp.set_property_native('chapter-list', entries)
    end
end)
