"""
Edit Logger Module

Logs changes to core tables as immutable audit entries, each with a UUID.
"""

import uuid
from datetime import datetime
from typing import Optional, Dict, Any, List


class EditLogger:
    """
    Logs edits to the database for audit tracking.

    Usage:
        logger = EditLogger(cursor, connection)
        logger.log_insert('locations', 123, {'name': 'Central Park', 'lat': 40.785091})
        logger.log_update('locations', 123, 'name', 'Central Park', 'Central Park NYC')
        logger.log_delete('locations', 123, {'name': 'Central Park', ...})
    """

    # Tables that should have edits logged
    TRACKED_TABLES = {
        'locations', 'location_alternate_names', 'location_tags',
        'websites', 'website_urls', 'website_locations', 'website_tags',
        'events', 'event_occurrences', 'event_urls', 'event_tags',
        'tags', 'tag_rules'
    }

    def __init__(self, cursor, connection, source: str = 'local', editor_info: str = None):
        """
        Initialize the edit logger.

        Args:
            cursor: Database cursor
            connection: Database connection
            source: Origin of edits ('local', 'website', or 'crawl')
            editor_info: Additional context (e.g., 'crawl_run:123', 'admin')
        """
        self.cursor = cursor
        self.connection = connection
        self.source = source
        self.editor_info = editor_info
        self.user_id = None
        self.editor_ip = None
        self.editor_user_agent = None

    def set_user_context(self, user_id: int = None, ip: str = None, user_agent: str = None):
        """Set user context for attribution."""
        self.user_id = user_id
        self.editor_ip = ip
        self.editor_user_agent = user_agent

    def _generate_uuid(self) -> str:
        """Generate a UUID for the edit."""
        return str(uuid.uuid4())

    def _serialize_value(self, value: Any) -> Optional[str]:
        """Convert a value to string for storage."""
        if value is None:
            return None
        if isinstance(value, (datetime,)):
            return value.isoformat()
        if isinstance(value, (dict, list)):
            import json
            return json.dumps(value, default=str)
        return str(value)

    def _insert_edit(self, table_name: str, record_id: int, field_name: Optional[str],
                     action: str, old_value: Any, new_value: Any) -> int:
        """Insert an edit record and return its ID."""
        edit_uuid = self._generate_uuid()

        self.cursor.execute("""
            INSERT INTO edits (
                edit_uuid, table_name, record_id, field_name, action,
                old_value, new_value, source, user_id, editor_ip,
                editor_user_agent, editor_info, applied_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        """, (
            edit_uuid,
            table_name,
            record_id,
            field_name,
            action,
            self._serialize_value(old_value),
            self._serialize_value(new_value),
            self.source,
            self.user_id,
            self.editor_ip,
            self.editor_user_agent,
            self.editor_info
        ))

        return self.cursor.lastrowid

    def log_insert(self, table_name: str, record_id: int, record_data: Dict[str, Any]) -> int:
        """
        Log an INSERT operation.

        Args:
            table_name: Name of the table
            record_id: ID of the inserted record
            record_data: Dict of field names to values

        Returns:
            Edit ID
        """
        if table_name not in self.TRACKED_TABLES:
            return None

        return self._insert_edit(
            table_name=table_name,
            record_id=record_id,
            field_name=None,
            action='INSERT',
            old_value=None,
            new_value=record_data
        )

    def log_update(self, table_name: str, record_id: int, field_name: str,
                   old_value: Any, new_value: Any) -> int:
        """
        Log an UPDATE operation for a single field.

        Args:
            table_name: Name of the table
            record_id: ID of the updated record
            field_name: Name of the field that changed
            old_value: Previous value
            new_value: New value

        Returns:
            Edit ID
        """
        if table_name not in self.TRACKED_TABLES:
            return None

        # Don't log if value didn't actually change
        if self._serialize_value(old_value) == self._serialize_value(new_value):
            return None

        return self._insert_edit(
            table_name=table_name,
            record_id=record_id,
            field_name=field_name,
            action='UPDATE',
            old_value=old_value,
            new_value=new_value
        )

    def log_updates(self, table_name: str, record_id: int,
                    old_record: Dict[str, Any], new_record: Dict[str, Any]) -> List[int]:
        """
        Log UPDATE operations for multiple fields by comparing old and new records.

        Args:
            table_name: Name of the table
            record_id: ID of the updated record
            old_record: Dict of old field values
            new_record: Dict of new field values

        Returns:
            List of edit IDs
        """
        edit_ids = []

        for field_name, new_value in new_record.items():
            old_value = old_record.get(field_name)
            edit_id = self.log_update(table_name, record_id, field_name, old_value, new_value)
            if edit_id:
                edit_ids.append(edit_id)

        return edit_ids

    def log_delete(self, table_name: str, record_id: int, record_data: Dict[str, Any]) -> int:
        """
        Log a DELETE operation.

        Args:
            table_name: Name of the table
            record_id: ID of the deleted record
            record_data: Dict of field names to values (snapshot before deletion)

        Returns:
            Edit ID
        """
        if table_name not in self.TRACKED_TABLES:
            return None

        return self._insert_edit(
            table_name=table_name,
            record_id=record_id,
            field_name=None,
            action='DELETE',
            old_value=record_data,
            new_value=None
        )
