-- Triggers whose bodies hold more than one statement. They are kept out of schema.sql because they
-- need DELIMITER, which only the mysql client and database/setup.py understand. Run after schema.sql;
-- setup.py runs both files. Safe to re-run.

-- Event tags and venue tags are separate namespaces (tags.scope). These triggers refuse a link,
-- alias or hierarchy edge across them. scripts/separate_tag_scopes.py installed the same triggers
-- on the existing database; see database/migrations/20260909_tag_scopes.md.
DELIMITER $$
CREATE OR REPLACE TRIGGER event_tags_scope_insert BEFORE INSERT ON event_tags FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> 'event' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'event_tags requires event tags';
    END IF; END$$
CREATE OR REPLACE TRIGGER event_tags_scope_update BEFORE UPDATE ON event_tags FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> 'event' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'event_tags requires event tags';
    END IF; END$$
CREATE OR REPLACE TRIGGER event_tag_blocks_scope_insert BEFORE INSERT ON event_tag_blocks FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> 'event' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'event_tag_blocks requires event tags';
    END IF; END$$
CREATE OR REPLACE TRIGGER event_tag_blocks_scope_update BEFORE UPDATE ON event_tag_blocks FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> 'event' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'event_tag_blocks requires event tags';
    END IF; END$$
CREATE OR REPLACE TRIGGER location_tags_scope_insert BEFORE INSERT ON location_tags FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> 'venue' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'location_tags requires venue tags';
    END IF; END$$
CREATE OR REPLACE TRIGGER location_tags_scope_update BEFORE UPDATE ON location_tags FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> 'venue' THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'location_tags requires venue tags';
    END IF; END$$
CREATE OR REPLACE TRIGGER tag_hierarchy_scope_insert BEFORE INSERT ON tag_hierarchy FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.parent_tag_id) <>
       (SELECT scope FROM tags WHERE id=NEW.child_tag_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Tag hierarchy cannot cross scopes';
    END IF; END$$
CREATE OR REPLACE TRIGGER tag_hierarchy_scope_update BEFORE UPDATE ON tag_hierarchy FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.parent_tag_id) <>
       (SELECT scope FROM tags WHERE id=NEW.child_tag_id) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Tag hierarchy cannot cross scopes';
    END IF; END$$
CREATE OR REPLACE TRIGGER tag_aliases_scope_insert BEFORE INSERT ON tag_aliases FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> NEW.scope THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Alias scope must match target';
    END IF; END$$
CREATE OR REPLACE TRIGGER tag_aliases_scope_update BEFORE UPDATE ON tag_aliases FOR EACH ROW BEGIN
    IF (SELECT scope FROM tags WHERE id=NEW.tag_id) <> NEW.scope THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Alias scope must match target';
    END IF; END$$
CREATE OR REPLACE TRIGGER tags_scope_update BEFORE UPDATE ON tags FOR EACH ROW BEGIN
    IF NEW.scope <> OLD.scope AND (
        EXISTS(SELECT 1 FROM event_tags WHERE tag_id=OLD.id) OR
        EXISTS(SELECT 1 FROM location_tags WHERE tag_id=OLD.id) OR
        EXISTS(SELECT 1 FROM event_tag_blocks WHERE tag_id=OLD.id) OR
        EXISTS(SELECT 1 FROM tag_hierarchy WHERE parent_tag_id=OLD.id OR child_tag_id=OLD.id) OR
        EXISTS(SELECT 1 FROM tag_aliases WHERE tag_id=OLD.id)) THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Cannot change scope of a referenced tag';
    END IF; END$$
DELIMITER ;
