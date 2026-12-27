const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const Utils = vm.runInNewContext(`${fs.readFileSync(path.join(__dirname, '../core/utils.js'), 'utf8')}; Utils`);
const versions = (name, ...short_titles) => [...Utils.titleVersions({ name, ...(short_titles.length && { short_titles }) })];

test('a name that fits is the only version', () => {
    assert.deepEqual(versions('Trivia'), ['Trivia']);
    assert.deepEqual(versions('Twenty-five characters ok'), ['Twenty-five characters ok']);
    assert.deepEqual(versions(''), []);
    assert.deepEqual(versions(undefined), []);
});
test('whole titles come first, and only the shortest is cut', () => {
    assert.deepEqual(versions('Harbor Film Club: The Long Way Home (1962)', 'Harbor Film Club: The Long Way Home', 'The Long Way Home'),
        ['Harbor Film Club: The Long Way Home (1962)', 'Harbor Film Club: The Long Way Home', 'The Long Way Home']);
    assert.deepEqual(versions('Birds in Action: Bird Behavior in Every Season', 'Birds in Action and in Every Season'),
        ['Birds in Action: Bird Behavior in Every Season', 'Birds in Action and in Every Season', 'Birds in Action and in Every…', 'Birds in Action…']);
});
test('a title too long for any label is never drawn whole', () => {
    const long = 'New Teams, Old Tricks, Borrowed Costumes and One Extremely Patient Stage Manager';
    const list = versions(`${long} (Free)`, long);
    assert.ok(list.every(title => title.length <= 59 && title.endsWith('…')), list.join('\n'));
    assert.ok(list.every((title, i) => !i || title.length < list[i - 1].length));
});
test('a cut ends after a whole word, act or bracket', () => {
    const shortest = (...names) => versions(...names).at(-1);
    assert.equal(shortest('Power Mat Pilates | Contemporary Edition'), 'Power Mat Pilates…');
    assert.equal(shortest('And I Am Aware of My Heart, It Opens'), 'And I Am Aware…');
    assert.equal(shortest('Hall Players Win Big (host: Drewry College)'), 'Hall Players Win Big…');
    assert.ok(versions('CRAVO, K. Hardy / Nene H, Mesme / Yasmin & Cutbird').includes('CRAVO, K. Hardy / Nene H…'));
    assert.ok(versions('Vera Amar // Holodeck // Dorothy Carlson // Scratch').includes('Vera Amar // Holodeck…'));
    // Nowhere good to stop: a long word, or a script without spaces
    assert.equal(shortest('Donaudampfschifffahrtsgesellschaft Fest').length, 23);
});
test('a search result shows the longest version its row has room for', () => {
    const title = (name, ...short_titles) => Utils.getEventTitle({ name, short_titles });
    assert.equal(title('NYE with the Sharon Crane Band'), 'NYE with the Sharon Crane Band');
    assert.equal(title('Harbor Library Movie: Practical Lessons (2026) (PG-13)', 'Harbor Library Movie: Practical Lessons', 'Practical Lessons'),
        'Harbor Library Movie: Practical Lessons');
    assert.equal(title('Long Walks Through the Wet Meadows of Early Spring'), 'Long Walks Through the Wet Meadows…');
    assert.equal(Utils.getEventTitle({}), '');
});
