import {createRoot} from 'react-dom/client';
import './tailwind.css';
import RecordsMockup from './routes/records-mockup.jsx';

// The records mockup's entry (frontend/records-mockup.html). It mounts the
// mockup page on its own: no router, no app provider, no service calls, so it
// cannot change what /agent shows.
createRoot(document.getElementById('root')).render(<RecordsMockup/>);
