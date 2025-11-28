import pytest
import pyvisa
from unittest.mock import Mock, MagicMock

from src.drivers.session.visa_session import VisaSession
from src.drivers.session.exceptions import (
    SessionNotFoundError,
    SessionTimeoutError,
    SessionConnectionError,
    SessionCommunicationError,
)


def test_session_not_found_error():
    mock_rm = Mock(spec=pyvisa.ResourceManager)
    mock_rm.open_resource.side_effect = pyvisa.errors.VisaIOError(
        pyvisa.constants.StatusCode.error_resource_not_found
    )
    
    with pytest.raises(SessionNotFoundError) as exc_info:
        VisaSession("TCPIP0::192.168.1.1::inst0::INSTR", rm=mock_rm)
    
    assert "Device not found" in str(exc_info.value)
    assert "TCPIP0::192.168.1.1::inst0::INSTR" in str(exc_info.value)


def test_session_timeout_error_on_connect():
    mock_rm = Mock(spec=pyvisa.ResourceManager)
    mock_rm.open_resource.side_effect = pyvisa.errors.VisaIOError(
        pyvisa.constants.StatusCode.error_timeout
    )
    
    with pytest.raises(SessionTimeoutError) as exc_info:
        VisaSession("TCPIP0::192.168.1.1::inst0::INSTR", rm=mock_rm)
    
    assert "Timeout while connecting" in str(exc_info.value)


def test_session_communication_error_on_write():
    mock_rm = Mock(spec=pyvisa.ResourceManager)
    mock_inst = MagicMock()
    mock_rm.open_resource.return_value = mock_inst
    mock_inst.write.side_effect = pyvisa.errors.VisaIOError(
        pyvisa.constants.StatusCode.error_io
    )
    
    session = VisaSession("TCPIP0::192.168.1.1::inst0::INSTR", rm=mock_rm)
    
    with pytest.raises(SessionCommunicationError) as exc_info:
        session.write("*IDN?")
    
    assert "Failed to write" in str(exc_info.value)


def test_session_timeout_error_on_query():
    mock_rm = Mock(spec=pyvisa.ResourceManager)
    mock_inst = MagicMock()
    mock_rm.open_resource.return_value = mock_inst
    mock_inst.query.side_effect = pyvisa.errors.VisaIOError(
        pyvisa.constants.StatusCode.error_timeout
    )
    
    session = VisaSession("TCPIP0::192.168.1.1::inst0::INSTR", rm=mock_rm)
    
    with pytest.raises(SessionTimeoutError) as exc_info:
        session.query("*IDN?")
    
    assert "Timeout querying" in str(exc_info.value)

